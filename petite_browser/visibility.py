"""OCR-assisted Markdown section filtering used by the evaluation spike."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_RAW_URL = re.compile(r"<https?://[^>]+>|https?://\S+")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_COMMON = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "is", "of", "on", "or", "the", "to", "with"}


@dataclass(frozen=True)
class MarkdownSection:
    heading: str | None
    level: int | None
    body: str

    @property
    def text(self) -> str:
        return " ".join(part for part in (self.heading, self.body) if part)


@dataclass(frozen=True)
class SectionEvidence:
    section: MarkdownSection
    status: str
    matched_tokens: int
    token_count: int


def tokens(text: str) -> set[str]:
    return {word.casefold() for word in _WORD.findall(text) if len(word) > 1 and word.casefold() not in _COMMON}


def split_sections(markdown: str) -> list[MarkdownSection]:
    """Split Crawl4AI Markdown on headings while preserving introductory text."""
    sections: list[MarkdownSection] = []
    heading: str | None = None
    level: int | None = None
    body: list[str] = []
    for line in markdown.splitlines():
        match = _HEADING.match(line)
        if match:
            if heading is not None or body:
                sections.append(MarkdownSection(heading, level, "\n".join(body).strip()))
            level, heading, body = len(match.group(1)), match.group(2), []
        else:
            body.append(line)
    if heading is not None or body:
        sections.append(MarkdownSection(heading, level, "\n".join(body).strip()))
    return [section for section in sections if section.text.strip()]


def classify_sections(markdown: str, ocr_texts: Iterable[str]) -> list[SectionEvidence]:
    """Classify sections using normalized OCR token overlap from sampled viewports."""
    visible_tokens = set().union(*(tokens(text) for text in ocr_texts))
    evidence: list[SectionEvidence] = []
    for section in split_sections(markdown):
        section_tokens = tokens(section.text)
        matched = len(section_tokens & visible_tokens)
        ratio = matched / max(1, len(section_tokens))
        if matched >= 2 and ratio >= 0.12:
            status = "visible"
        elif section.heading and tokens(section.heading) & visible_tokens:
            status = "uncertain"
        elif len(section_tokens) <= 4:
            status = "uncertain"
        else:
            status = "hidden_or_collapsed"
        evidence.append(SectionEvidence(section, status, matched, len(section_tokens)))
    return evidence


def compact_from_first_viewport(markdown: str, ocr_text: str) -> str:
    """Keep only Crawl4AI line spans supported by the initial OCR viewport."""
    visible = tokens(ocr_text)
    output: list[str] = []
    for line in markdown.splitlines():
        heading = _HEADING.match(line)
        source = _LINK.sub(r"\1", line).strip()
        if not source or source.startswith("!"):
            continue
        words = source.split()
        matches = [index for index, word in enumerate(words) if tokens(word) & visible]
        minimum = 1 if heading else 2
        if len(matches) < minimum:
            continue
        start, end = min(matches), max(matches) + 1
        fragment = " ".join(words[start:end])
        if start or end < len(words):
            fragment += "…"
        if heading:
            output.append("#" * len(heading.group(1)) + " " + fragment)
        else:
            output.append(fragment)
    return "\n".join(output).strip() + "\n"


def compact_markdown(evidence: Iterable[SectionEvidence]) -> str:
    """Emit visible/uncertain Markdown with images and raw URL destinations removed."""
    retained = [item.section for item in evidence if item.status != "hidden_or_collapsed"]
    parts: list[str] = []
    for section in retained:
        if section.heading:
            parts.append("#" * (section.level or 2) + " " + section.heading)
        body = re.sub(r"!\[[^]]*\]\([^)]*\)", "", section.body)
        body = _LINK.sub(lambda match: match.group(1), body)
        body = _RAW_URL.sub("", body)
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
        if body:
            parts.append(body)
    return "\n\n".join(parts).strip() + "\n"
