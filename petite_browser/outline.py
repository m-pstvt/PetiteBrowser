"""Small, deterministic outline generation for the first API response."""

from __future__ import annotations

import re
from typing import Any

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_RAW_URL = re.compile(r"<?https?://\S+>?", re.IGNORECASE)


def _plain_text(text: str) -> str:
    """Remove Markdown destinations before text enters an outline response."""
    text = _LINK.sub(r"\1", text)
    text = _RAW_URL.sub("", text)
    text = re.sub(r"[*_`]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _summary(lines: list[str], limit: int = 240) -> str:
    text = " ".join(line.strip() for line in lines if line.strip())
    text = _plain_text(text)
    return text[:limit].rstrip()


def sections_from_markdown(markdown: str, *, max_sections: int = 8) -> list[dict[str, str]]:
    """Derive compact semantic sections from Markdown headings."""
    sections: list[dict[str, str]] = []
    current_label: str | None = None
    current_lines: list[str] = []
    for line in markdown.splitlines():
        match = _HEADING.match(line)
        if match:
            if current_label:
                sections.append({"label": current_label, "summary": _summary(current_lines)})
            current_label, current_lines = _plain_text(match.group(2)), []
        elif current_label:
            current_lines.append(line)
    if current_label:
        sections.append({"label": current_label, "summary": _summary(current_lines)})
    if not sections and (summary := _summary(markdown.splitlines())):
        sections.append({"label": "Page content", "summary": summary})
    return sections[:max_sections]


def build_outline(*, title: str, markdown: str, links: list[dict[str, Any]]) -> dict[str, Any]:
    """Assign response-local IDs to semantic sections and visible links."""
    sections = sections_from_markdown(markdown)
    identified_sections = [
        {"id": f"s{index}", "kind": "content", **section}
        for index, section in enumerate(sections, start=1)
    ]
    actions = [
        {"id": f"l{index}", "kind": "link", "label": link["label"], "section_id": "s1"}
        for index, link in enumerate(links, start=1)
        if link.get("label")
    ]
    if not identified_sections:
        identified_sections = [{"id": "s1", "kind": "content", "label": title or "Page", "summary": ""}]
    return {"title": title, "sections": identified_sections, "actions": actions}
