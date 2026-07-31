"""Semantic atoms extracted from Crawl4AI Markdown rather than visual line layout."""

from __future__ import annotations

from dataclasses import dataclass

from markdown_it import MarkdownIt


@dataclass(frozen=True)
class MarkdownAtom:
    kind: str
    text: str
    href: str | None = None
    heading_level: int | None = None


@dataclass(frozen=True)
class MarkdownBlock:
    """One CAI block, preserving the inline atoms that belong together."""

    kind: str
    atoms: tuple[MarkdownAtom, ...]
    heading_level: int | None = None

    @property
    def text(self) -> str:
        return " ".join(atom.text for atom in self.atoms).strip()


def _inline_atoms(children: list, *, kind: str, heading_level: int | None) -> list[MarkdownAtom]:
    atoms: list[MarkdownAtom] = []
    plain: list[str] = []
    link_text: list[str] | None = None
    link_href: str | None = None

    def emit_plain() -> None:
        text = "".join(plain).strip()
        if text:
            atoms.append(MarkdownAtom(kind, text, heading_level=heading_level))
        plain.clear()

    for child in children:
        if child.type == "link_open":
            emit_plain()
            link_text, link_href = [], child.attrGet("href")
        elif child.type == "link_close":
            text = "".join(link_text or []).strip()
            if text:
                atoms.append(MarkdownAtom("link", text, href=link_href, heading_level=heading_level))
            link_text, link_href = None, None
        elif child.type == "image":
            continue
        elif child.type in {"text", "code_inline", "softbreak", "hardbreak"}:
            value = " " if child.type in {"softbreak", "hardbreak"} else child.content
            (link_text if link_text is not None else plain).append(value)
    emit_plain()
    return atoms


def markdown_atoms(markdown: str) -> list[MarkdownAtom]:
    """Split Markdown links/text/images even when nested within list headings."""
    parser = MarkdownIt("commonmark")
    atoms: list[MarkdownAtom] = []
    heading_level: int | None = None
    for token in parser.parse(markdown):
        if token.type == "heading_open":
            heading_level = int(token.tag[1])
        elif token.type == "heading_close":
            heading_level = None
        elif token.type == "inline" and token.children:
            atoms.extend(_inline_atoms(token.children, kind="heading" if heading_level else "text", heading_level=heading_level))
    return atoms

def markdown_blocks(markdown: str) -> list[MarkdownBlock]:
    """Preserve CAI block boundaries instead of flattening inline atoms."""
    parser = MarkdownIt("commonmark")
    blocks: list[MarkdownBlock] = []
    heading_level: int | None = None
    for token in parser.parse(markdown):
        if token.type == "heading_open":
            heading_level = int(token.tag[1])
        elif token.type == "heading_close":
            heading_level = None
        elif token.type == "inline" and token.children:
            kind = "heading" if heading_level else "text"
            atoms = tuple(_inline_atoms(token.children, kind=kind, heading_level=heading_level))
            if atoms:
                blocks.append(MarkdownBlock(kind, atoms, heading_level))
    return blocks


def ocr_visible_atoms(markdown: str, ocr_text: str) -> list[MarkdownAtom]:
    """Return only Crawl4AI atoms with a contiguous OCR-backed visible span."""
    from .visibility import tokens

    visible = tokens(ocr_text)
    retained: list[MarkdownAtom] = []
    for atom in markdown_atoms(markdown):
        words = atom.text.split()
        matches = [index for index, word in enumerate(words) if tokens(word) & visible]
        groups: list[list[int]] = []
        for index in matches:
            if groups and index == groups[-1][-1] + 1:
                groups[-1].append(index)
            else:
                groups.append([index])
        best = max(groups, key=len, default=[])
        minimum = 1 if atom.kind in {"link", "heading"} else 3
        if len(best) < minimum:
            continue
        start, end = best[0], best[-1] + 1
        text = " ".join(words[start:end])
        if start or end < len(words):
            text += "…"
        retained.append(MarkdownAtom(atom.kind, text, atom.href, atom.heading_level))
    return retained
