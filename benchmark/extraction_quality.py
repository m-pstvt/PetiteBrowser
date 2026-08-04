#!/usr/bin/env python3
"""Measure Petite atom recall against Crawl4AI raw Markdown from one DOM."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from petite_browser.browser import BrowserSession  # noqa: E402
from petite_browser.fidelity import fidelity_report, geometry_atoms, markdown_atoms  # noqa: E402
from petite_browser.markdown import rendered_html_to_markdown  # noqa: E402


async def measure(source: str, threshold: float, max_nodes: int, *, fixture: bool = False) -> dict:
    browser = BrowserSession()
    await browser.open()
    try:
        if fixture:
            fixture_path = Path(source).resolve()
            if not fixture_path.is_file():
                raise FileNotFoundError(f"fixture does not exist: {fixture_path}")
            if browser.page is None:
                raise RuntimeError("browser session is not open")
            await browser.page.set_content(
                fixture_path.read_text(encoding="utf-8"),
                wait_until="domcontentloaded",
            )
            final_url = fixture_path.as_uri()
        else:
            final_url = await browser.navigate(source)
            await browser.dismiss_transient_overlays()
        geometry = await browser.content_geometry(max_nodes=max_nodes)
        reference_html = await browser.readable_content_html()
        title = await browser.title()
    finally:
        await browser.close()

    raw_markdown = await rendered_html_to_markdown(reference_html)
    reference = markdown_atoms(raw_markdown)
    petite = geometry_atoms(geometry)
    report = fidelity_report(reference, petite, threshold=threshold)
    report.update(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "source_type": "fixture" if fixture else "url",
            "requested_url": None if fixture else source,
            "final_url": final_url,
            "title": title,
            "reference": "crawl4ai_raw_markdown_same_rendered_primary_dom",
            "max_nodes": max_nodes,
        }
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="HTTP(S) URL, or an HTML path with --fixture")
    parser.add_argument(
        "--fixture",
        action="store_true",
        help="load source as local HTML with Playwright set_content; no DNS or HTTP is used",
    )
    parser.add_argument("--threshold", type=float, default=0.90)
    parser.add_argument("--max-nodes", type=int, default=10_000)
    parser.add_argument("--max-misses", type=int, default=20)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 0 < args.threshold <= 1:
        parser.error("--threshold must be greater than zero and at most one")

    if not args.fixture and not args.source.startswith(("http://", "https://")):
        parser.error("source must use http or https unless --fixture is supplied")

    report = asyncio.run(measure(args.source, args.threshold, args.max_nodes, fixture=args.fixture))
    print(f"# {report['title']}")
    print(f"Reference atoms: {report['reference_atoms']}")
    print(f"Petite atoms:    {report['petite_atoms']}")
    print(f"Matched atoms:   {report['matched_atoms']}")
    print(f"Content recall:  {report['content_recall']:.2%}")
    print(f"Mean similarity: {report['mean_similarity']:.2%}")
    print(f"Threshold:       {report['threshold']:.0%}")

    misses = [match for match in report["matches"] if not match["passed"]]
    if misses:
        print("\n## Unmatched or partial reference atoms")
        for match in misses[: args.max_misses]:
            candidate = match["petite"]["text"] if match["petite"] else "<none>"
            print(f"- {match['similarity']:.2%}: {match['reference']['text']}")
            print(f"  best Petite: {candidate}")
        if len(misses) > args.max_misses:
            print(f"- {len(misses) - args.max_misses} more misses omitted")

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(report, ensure_ascii=False) + "\n")
        print(f"\nAppended JSON result to {args.output}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
