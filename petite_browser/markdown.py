"""Convert a rendered Playwright DOM snapshot into Crawl4AI Markdown.

Playwright deliberately owns browser state.  This adapter only converts the
post-interaction HTML returned by ``page.content()``; it never asks Crawl4AI to
navigate independently.
"""

from __future__ import annotations

from collections.abc import Callable
import re
from typing import Any


class MarkdownConversionError(RuntimeError):
    """Raised when Crawl4AI cannot produce Markdown from a DOM snapshot."""


def clean_markdown(markdown: str) -> str:
    """Remove JavaScript accidentally emitted as an image description by a page."""
    def replace_image(match: re.Match[str]) -> str:
        alt_text = match.group(1)
        if len(alt_text) > 160 or re.search(r"\\[{}()]|\b(function|window|document|onload)\b", alt_text, re.IGNORECASE):
            return ""
        return match.group(0)
    return re.sub(r"!\[([^]]*)\]\([^)]*\)", replace_image, markdown)

def _markdown_text(result: Any) -> str:
    """Return Markdown across Crawl4AI result shapes used by supported releases."""
    markdown = getattr(result, "markdown", None)
    if isinstance(markdown, str):
        return markdown
    raw_markdown = getattr(markdown, "raw_markdown", None)
    if isinstance(raw_markdown, str):
        return raw_markdown
    raise MarkdownConversionError("Crawl4AI returned no Markdown content")


async def rendered_html_to_markdown(
    html: str,
    *,
    crawler_factory: Callable[[], Any] | None = None,
    run_config: Any | None = None,
) -> str:
    """Convert rendered HTML with Crawl4AI without issuing a network request.

    ``crawler_factory`` is injectable to keep unit tests independent of a local
    browser installation.  ``run_config`` is passed through for future tuning.
    """
    if not isinstance(html, str) or not html.strip():
        raise ValueError("html must be a non-empty string")

    if crawler_factory is None:
        from crawl4ai import AsyncWebCrawler

        crawler_factory = AsyncWebCrawler

    try:
        async with crawler_factory() as crawler:
            result = await crawler.arun(url=f"raw:{html}", config=run_config)
    except MarkdownConversionError:
        raise
    except Exception as error:
        raise MarkdownConversionError("Crawl4AI conversion failed") from error

    if not getattr(result, "success", True):
        detail = getattr(result, "error_message", None) or "unknown Crawl4AI error"
        raise MarkdownConversionError(f"Crawl4AI conversion failed: {detail}")
    return clean_markdown(_markdown_text(result))
