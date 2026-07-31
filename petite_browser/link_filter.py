"""Deduplicate browser links before they become compact action IDs."""

from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache
import re
from urllib.parse import urljoin, urlsplit, urlunsplit


_OCR_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def canonical_target(url: str, *, base_url: str | None = None) -> str:
    """Compare navigations without fragments or cosmetic trailing slashes."""
    if base_url:
        url = urljoin(base_url, url)
    parsed = urlsplit(url)
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.casefold(), parsed.netloc.casefold(), path, parsed.query, ""))


def navigation_target(url: str, *, base_url: str | None = None) -> str:
    """Identity for a followable link, retaining meaningful in-page fragments."""
    resolved = urljoin(base_url, url) if base_url else url
    parsed = urlsplit(resolved)
    target = canonical_target(resolved)
    return target + (f"#{parsed.fragment}" if parsed.fragment else "")


def _ocr_words(text: str) -> list[str]:
    return [word.casefold() for word in _OCR_WORD.findall(text)]


@lru_cache(maxsize=2048)
def _edit_distance(left: str, right: str) -> int:
    """Small Levenshtein distance implementation for noisy OCR tokens."""
    if len(left) < len(right):
        left, right = right, left
    row = list(range(len(right) + 1))
    for left_index, left_char in enumerate(left, start=1):
        next_row = [left_index]
        for right_index, right_char in enumerate(right, start=1):
            next_row.append(min(
                row[right_index] + 1,
                next_row[-1] + 1,
                row[right_index - 1] + (left_char != right_char),
            ))
        row = next_row
    return row[-1]


def _word_score(label_word: str, ocr_word: str) -> int:
    if label_word == ocr_word:
        return 3
    distance = _edit_distance(label_word, ocr_word)
    if distance == 1 or (len(label_word) >= 5 and distance / len(label_word) <= 0.2):
        return 2
    return -3


def ocr_matched_label(label: str, ocr_text: str) -> str | None:
    """Return the OCR-supported portion of a visible DOM label.

    Smith-Waterman local alignment lets a long accessible label match the
    shortened (and occasionally misspelled) text that OCR sees. The returned
    words always come from the DOM label, while OCR remains visibility evidence
    only.
    """
    label_parts = label.split()
    label_tokens = [
        (word, part_index)
        for part_index, part in enumerate(label_parts)
        for word in _ocr_words(part)
    ]
    label_words = [word for word, _ in label_tokens]
    ocr_words = _ocr_words(ocr_text)
    if not label_words or not ocr_words:
        return None

    # Each cell stores score, label start index, and number of aligned words.
    previous = [(0, 0, 0)] * (len(ocr_words) + 1)
    best_score, best_start, best_end, best_words = 0, 0, 0, 0
    candidates: list[tuple[int, int, int, int]] = []
    for label_index, label_word in enumerate(label_words, start=1):
        current = [(0, label_index, 0)]
        for ocr_index, ocr_word in enumerate(ocr_words, start=1):
            diagonal_score, diagonal_start, diagonal_words = previous[ocr_index - 1]
            score = diagonal_score + _word_score(label_word, ocr_word)
            start = diagonal_start
            aligned_words = diagonal_words + 1
            for candidate_score, candidate_start, candidate_words in (
                (previous[ocr_index][0] - 2, previous[ocr_index][1], previous[ocr_index][2]),
                (current[ocr_index - 1][0] - 2, current[ocr_index - 1][1], current[ocr_index - 1][2]),
            ):
                if candidate_score > score:
                    score, start, aligned_words = candidate_score, candidate_start, candidate_words
            if score <= 0:
                score, start, aligned_words = 0, label_index, 0
            current.append((score, start, aligned_words))
            candidates.append((score, start, label_index, aligned_words))
            if score > best_score or (score == best_score and aligned_words > best_words):
                best_score, best_start, best_end, best_words = score, start, label_index, aligned_words
        previous = current

    minimum_words = 1 if len(label_words) <= 2 else 3
    if best_words < minimum_words or best_score < minimum_words * 2:
        return None
    # OCR from a product grid often reads title columns row-by-row. Prefer an
    # earlier label span when it has nearly the same evidence, so a product
    # stays identifiable instead of beginning at a generic later phrase.
    minimum_score = max(minimum_words * 2, int(best_score * 0.6))
    best_score, best_start, best_end, best_words = min(
        (
            candidate
            for candidate in candidates
            if candidate[0] >= minimum_score and candidate[3] >= minimum_words
        ),
        key=lambda candidate: (candidate[1], -candidate[0], -candidate[3]),
    )
    start_part = label_tokens[best_start][1]
    end_part = label_tokens[best_end - 1][1] + 1
    matched = " ".join(label_parts[start_part:end_part]).strip()
    if not matched:
        return None
    return matched + ("…" if best_end < len(label_words) else "")


def unique_navigation_links(links: Iterable[dict[str, str]], *, current_url: str) -> list[dict[str, str]]:
    """Drop self-links and retain only the first visible occurrence per target."""
    current = canonical_target(current_url)
    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for link in links:
        href = link.get("href", "")
        if not href:
            continue
        canonical = canonical_target(href)
        fragment = urlsplit(href).fragment
        # A descriptive in-page anchor (for example, "19 Reviews") is a
        # useful action. Generic #top/Home links remain self-link chrome.
        target = (
            navigation_target(href)
            if canonical == current and fragment and len(_ocr_words(link.get("label", ""))) >= 2
            else canonical
        )
        if target == current or target in seen:
            continue
        seen.add(target)
        unique.append(link)
    return unique
