#!/usr/bin/env python3
"""Create Crawl4AI, OCR-filtered, and compact Markdown artifacts for one URL."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path

from petite_browser.atoms import ocr_visible_atoms
from petite_browser.browser import BrowserSession
from petite_browser.link_filter import unique_navigation_links
from petite_browser.markdown import rendered_html_to_markdown
from petite_browser.ocr import ocr_screenshot
from petite_browser.visibility import classify_sections


async def run(url: str, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    async with BrowserSession() as browser:
        await browser.navigate(url)
        await browser.dismiss_cookie_consent()
        first = await browser.screenshot()
        await browser.page.evaluate("window.scrollBy(0, window.innerHeight)")
        second = await browser.screenshot()
        await browser.page.evaluate("window.scrollTo(0, 0)")
        markdown = await rendered_html_to_markdown(await browser.rendered_html())
        links = unique_navigation_links(await browser.visible_links(), current_url=browser.page.url)

    ocr_first, ocr_second = await asyncio.gather(ocr_screenshot(first), ocr_screenshot(second))
    evidence = classify_sections(markdown, (ocr_first,))
    filtered = "\n\n".join(
        section.section.text for section in evidence if section.status != "hidden_or_collapsed"
    ).strip() + "\n"
    atoms = ocr_visible_atoms(markdown, ocr_first)
    dom_link_ids = {link["label"].casefold(): f"l{index}" for index, link in enumerate(links, start=1)}
    compact_lines = []
    seen_atom_text: set[str] = set()
    emitted_link_ids: set[str] = set()
    for atom in atoms:
        text = re.sub(r"\b(\w+)(?:\s+\1\b)+", r"\1", atom.text, flags=re.IGNORECASE)
        if atom.kind == "heading":
            compact_lines.append("#" * (atom.heading_level or 2) + " " + text)
        elif atom.kind == "link" and text.casefold() in dom_link_ids:
            link_id = dom_link_ids[text.casefold()]
            emitted_link_ids.add(link_id)
            compact_lines.append(f"{text} [{link_id}]")
        elif atom.kind == "text":
            compact_lines.append(text)
    deduplicated_lines: list[str] = []
    for line in compact_lines:
        key = line.casefold()
        if key not in seen_atom_text:
            seen_atom_text.add(key)
            deduplicated_lines.append(line)
    compact_lines = deduplicated_lines
    compact = "\n\n".join(compact_lines).strip() + "\n"
    seen_labels: set[str] = set()
    actions: list[tuple[str, str]] = []
    for index, link in enumerate(links, start=1):
        label = link["label"]
        link_id = f"l{index}"
        if label.casefold() not in seen_labels:
            seen_labels.add(label.casefold())
            if link_id not in emitted_link_ids:
                actions.append((link_id, label))
    if actions:
        compact = compact.rstrip() + "\n\n## Actions\n" + "\n".join(f"- {label} [{link_id}]" for link_id, label in actions) + "\n"
    (output_dir / "01-crawl4ai.md").write_text(markdown)
    (output_dir / "02-ocr-filtered.md").write_text(filtered)
    (output_dir / "03-compact.md").write_text(compact)
    (output_dir / "ocr-viewport-1.txt").write_text(ocr_first)
    (output_dir / "ocr-viewport-2.txt").write_text(ocr_second)
    metrics = {
        "raw_chars": len(markdown),
        "compact_chars": len(compact),
        "reduction_percent": round((1 - len(compact) / max(1, len(markdown))) * 100, 1),
        "visible_link_count": len(actions),
        "sections": [
            {"heading": item.section.heading, "status": item.status, "matched_tokens": item.matched_tokens, "token_count": item.token_count}
            for item in evidence
        ],
    }
    (output_dir / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print(json.dumps(metrics, indent=2))
    print(f"artifacts: {output_dir}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--output-dir", type=Path, default=Path("spike-output"))
    args = parser.parse_args()
    asyncio.run(run(args.url, args.output_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
