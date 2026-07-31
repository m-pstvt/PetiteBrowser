#!/usr/bin/env python3
"""Create Crawl4AI, OCR-filtered, and compact Markdown artifacts for one URL."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from petite_browser.browser import BrowserSession
from petite_browser.compact import compact_page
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
        page_url = browser.page.url
        links = unique_navigation_links(await browser.visible_links(), current_url=page_url)

    ocr_first, ocr_second = await asyncio.gather(ocr_screenshot(first), ocr_screenshot(second))
    evidence = classify_sections(markdown, (ocr_first,))
    filtered = "\n\n".join(
        section.section.text for section in evidence if section.status != "hidden_or_collapsed"
    ).strip() + "\n"
    compact, _ = compact_page(markdown, ocr_first, links, page_url=page_url)
    (output_dir / "01-crawl4ai.md").write_text(markdown)
    (output_dir / "02-ocr-filtered.md").write_text(filtered)
    (output_dir / "03-compact.md").write_text(compact)
    (output_dir / "ocr-viewport-1.txt").write_text(ocr_first)
    (output_dir / "ocr-viewport-2.txt").write_text(ocr_second)
    metrics = {
        "raw_chars": len(markdown),
        "compact_chars": len(compact),
        "reduction_percent": round((1 - len(compact) / max(1, len(markdown))) * 100, 1),
        "visible_link_count": len(links),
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
