"""Differential text-fidelity metrics for rendered page atoms."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from html import unescape
import re
import unicodedata
from typing import Any, Iterable

from markdown_it import MarkdownIt


_BLOCK_TAGS = {"p", "blockquote", "li", "dt", "dd", "figcaption"}
_HEADING_TAGS = {f"h{level}" for level in range(1, 7)}
_CURRENCY = "£€$¥₹%"


@dataclass(frozen=True)
class TextAtom:
    """One independently comparable readable unit."""

    kind: str
    text: str
    source: str = ""
    link_density: float = 0.0


@dataclass(frozen=True)
class AtomMatch:
    """The best Petite candidate for one reference atom."""

    reference: TextAtom
    petite: TextAtom | None
    similarity: float
    passed: bool


def normalize_text(value: str) -> str:
    """Normalize presentation differences without changing word order."""
    value = unicodedata.normalize("NFKC", unescape(value or "")).casefold()
    value = re.sub(r"!\[([^]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"\[([^]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"\[([^]]+)\]\[[^]]*\]", r"\1", value)
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(rf"[^\w{re.escape(_CURRENCY)}]+", " ", value)
    return " ".join(value.split())


def levenshtein_distance(left: str, right: str) -> int:
    """Return edit distance using memory linear in the shorter input."""
    if left == right:
        return 0
    if len(left) < len(right):
        left, right = right, left
    if not right:
        return len(left)
    previous = list(range(len(right) + 1))
    for row, left_character in enumerate(left, start=1):
        current = [row]
        for column, right_character in enumerate(right, start=1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[column] + 1,
                    previous[column - 1] + (left_character != right_character),
                )
            )
        previous = current
    return previous[-1]


def levenshtein_similarity(left: str, right: str) -> float:
    """Return normalized similarity in the inclusive range 0..1."""
    left, right = normalize_text(left), normalize_text(right)
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return 1.0 - levenshtein_distance(left, right) / max(len(left), len(right))


def aligned_similarity(reference: str, candidate: str) -> float:
    """Compare an atom with a candidate or its best same-sized token window.

    Window matching permits several adjacent reference paragraphs to map to
    distinct spans of one deliberately merged Petite paragraph.
    """
    reference_normalized = normalize_text(reference)
    candidate_normalized = normalize_text(candidate)
    if not reference_normalized or not candidate_normalized:
        return float(reference_normalized == candidate_normalized)
    if reference_normalized in candidate_normalized or candidate_normalized in reference_normalized:
        return 1.0

    reference_words = reference_normalized.split()
    candidate_words = candidate_normalized.split()
    if len(candidate_words) < len(reference_words):
        reference_words, candidate_words = candidate_words, reference_words
    reference_value = " ".join(reference_words)
    window_size = len(reference_words)
    best = levenshtein_similarity(reference_value, " ".join(candidate_words))
    if len(candidate_words) <= window_size + 4:
        return best

    # SequenceMatcher identifies the likely alignment cheaply; Levenshtein is
    # then evaluated only around that location instead of at every possible
    # character window on an article-sized block.
    blocks = SequenceMatcher(None, reference_words, candidate_words, autojunk=False).get_matching_blocks()
    anchor = max(blocks, key=lambda block: block.size)
    aligned_start = max(0, anchor.b - anchor.a)
    for size in range(max(1, window_size - 1), window_size + 2):
        for start in range(max(0, aligned_start - 2), min(len(candidate_words) - size, aligned_start + 2) + 1):
            window = candidate_words[start : start + size]
            score = levenshtein_similarity(reference_value, " ".join(window))
            if score > best:
                best = score
                if best >= 0.999:
                    return 1.0
    return best


def _inline_text(token: Any) -> tuple[str, float]:
    values: list[str] = []
    linked_characters = 0
    link_depth = 0
    for child in token.children or []:
        if child.type == "link_open":
            link_depth += 1
            continue
        if child.type == "link_close":
            link_depth = max(0, link_depth - 1)
            continue
        if child.type in {"text", "code_inline"}:
            values.append(child.content)
            if link_depth:
                linked_characters += len(child.content.strip())
        elif child.type == "image":
            values.append(child.content)
            if link_depth:
                linked_characters += len(child.content.strip())
        elif child.type in {"softbreak", "hardbreak"}:
            values.append(" ")
        elif child.type == "html_inline":
            values.append(re.sub(r"<[^>]+>", " ", child.content))
    text = " ".join("".join(values).split())
    return text, linked_characters / max(1, len(text))


def markdown_atoms(markdown: str, *, include_navigation: bool = False) -> list[TextAtom]:
    """Turn raw Markdown into ordered headings, paragraphs, and list atoms."""
    parser = MarkdownIt("commonmark")
    try:
        parser.enable("table")
    except KeyError:
        pass
    tokens = parser.parse(markdown or "")
    atoms: list[TextAtom] = []
    block_kind = "paragraph"
    list_depth = 0
    table_row: list[str] | None = None
    table_row_linked = 0.0

    def append(kind: str, text: str, source: str, link_density: float = 0.0) -> None:
        if not normalize_text(text):
            return
        navigation_like = link_density >= 0.80 and len(normalize_text(text).split()) <= 24
        if include_navigation or not navigation_like:
            atoms.append(TextAtom(kind, text, source, round(link_density, 4)))

    for token in tokens:
        if token.type in {"bullet_list_open", "ordered_list_open"}:
            list_depth += 1
        elif token.type in {"bullet_list_close", "ordered_list_close"}:
            list_depth = max(0, list_depth - 1)
        elif token.type == "heading_open":
            block_kind = "heading"
        elif token.type == "paragraph_open":
            block_kind = "list_item" if list_depth else "paragraph"
        elif token.type == "tr_open":
            table_row = []
            table_row_linked = 0.0
        elif token.type == "tr_close":
            if table_row:
                append("table_row", " · ".join(table_row), f"markdown:{token.map}", table_row_linked / len(table_row))
            table_row = None
        elif token.type == "inline":
            text, link_density = _inline_text(token)
            if table_row is not None:
                if normalize_text(text):
                    table_row.append(text)
                    table_row_linked += link_density
            else:
                append(block_kind, text, f"markdown:{token.map}", link_density)
        elif token.type == "html_block":
            text = " ".join(re.sub(r"<[^>]+>", " ", token.content).split())
            append("paragraph", text, f"markdown:{token.map}")
    return atoms


def _geometry_text(node: dict[str, Any]) -> str:
    content_text = " ".join((node.get("contentText") or "").split())
    if content_text:
        return content_text
    values: list[str] = []

    def visit(current: dict[str, Any]) -> None:
        value = " ".join((current.get("label") or current.get("text") or "").split())
        if value and value not in values:
            values.append(value)
        for child in current.get("children", []):
            visit(child)

    visit(node)
    return " ".join(values)


def geometry_atoms(tree: dict[str, Any]) -> list[TextAtom]:
    """Extract the readable atoms currently available to the V2 projector."""
    atoms: list[TextAtom] = []

    def visit(node: dict[str, Any], path: str) -> None:
        tag = node.get("sourceTag") or node.get("tag") or "group"
        children = node.get("children", [])
        child_tags = {child.get("sourceTag") or child.get("tag") for child in children}
        kind = "heading" if tag in _HEADING_TAGS else ""
        if tag in _BLOCK_TAGS:
            kind = "list_item" if tag == "li" else "paragraph"
        if tag == "tr":
            kind = "table_row"
        # Containers whose semantic block children will be emitted separately
        # must not create duplicate parent atoms.
        has_block_children = bool(child_tags & (_BLOCK_TAGS | _HEADING_TAGS | {"tr"}))
        if kind and not (tag in _BLOCK_TAGS and has_block_children):
            text = _geometry_text(node)
            if normalize_text(text):
                atoms.append(TextAtom(kind, text, path))
        for index, child in enumerate(children):
            visit(child, f"{path}/{tag}[{index}]")

    visit(tree, "root")
    return atoms


def match_atoms(
    reference_atoms: Iterable[TextAtom],
    petite_atoms: Iterable[TextAtom],
    *,
    threshold: float = 0.90,
) -> list[AtomMatch]:
    """Find the most textually faithful Petite atom for every reference atom."""
    candidates = list(petite_atoms)
    candidate_profiles = [
        (candidate, normalize_text(candidate.text), set(normalize_text(candidate.text).split()))
        for candidate in candidates
    ]
    matches: list[AtomMatch] = []
    for reference in reference_atoms:
        reference_value = normalize_text(reference.text)
        reference_tokens = set(reference_value.split())
        best_atom: TextAtom | None = None
        best_score = 0.0
        shortlist: list[tuple[float, TextAtom]] = []
        for candidate, candidate_value, candidate_tokens in candidate_profiles:
            if reference_tokens and candidate_tokens and not reference_tokens & candidate_tokens:
                continue
            overlap = len(reference_tokens & candidate_tokens) / max(1, len(reference_tokens))
            length_ratio = min(len(reference_value), len(candidate_value)) / max(1, len(reference_value), len(candidate_value))
            containment = float(reference_value in candidate_value or candidate_value in reference_value)
            shortlist.append((containment * 2 + overlap + length_ratio * 0.25, candidate))
        for _, candidate in sorted(shortlist, key=lambda item: item[0], reverse=True)[:6]:
            score = aligned_similarity(reference.text, candidate.text)
            if score > best_score:
                best_atom, best_score = candidate, score
        matches.append(AtomMatch(reference, best_atom, best_score, best_score >= threshold))
    return matches


def fidelity_report(
    reference_atoms: Iterable[TextAtom],
    petite_atoms: Iterable[TextAtom],
    *,
    threshold: float = 0.90,
) -> dict[str, Any]:
    """Return serializable recall, fidelity, and mismatch diagnostics."""
    reference, petite = list(reference_atoms), list(petite_atoms)
    matches = match_atoms(reference, petite, threshold=threshold)
    passed = [match for match in matches if match.passed]
    recall = len(passed) / len(matches) if matches else 1.0
    mean_similarity = sum(match.similarity for match in matches) / len(matches) if matches else 1.0
    return {
        "threshold": threshold,
        "reference_atoms": len(reference),
        "petite_atoms": len(petite),
        "matched_atoms": len(passed),
        "content_recall": round(recall, 4),
        "mean_similarity": round(mean_similarity, 4),
        "passed": recall >= threshold,
        "matches": [
            {
                "reference": asdict(match.reference),
                "petite": asdict(match.petite) if match.petite else None,
                "similarity": round(match.similarity, 4),
                "passed": match.passed,
            }
            for match in matches
        ],
    }
