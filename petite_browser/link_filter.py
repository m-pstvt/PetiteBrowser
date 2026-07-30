"""Deduplicate browser links before they become compact action IDs."""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlsplit, urlunsplit


def canonical_target(url: str) -> str:
    """Compare navigations without fragments or cosmetic trailing slashes."""
    parsed = urlsplit(url)
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.casefold(), parsed.netloc.casefold(), path, parsed.query, ""))


def unique_navigation_links(links: Iterable[dict[str, str]], *, current_url: str) -> list[dict[str, str]]:
    """Drop self-links and retain only the first visible occurrence per target."""
    current = canonical_target(current_url)
    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for link in links:
        href = link.get("href", "")
        if not href:
            continue
        target = canonical_target(href)
        if target == current or target in seen:
            continue
        seen.add(target)
        unique.append(link)
    return unique
