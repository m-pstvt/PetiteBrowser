"""DOM-first session service for the v2 Markdown API."""

from __future__ import annotations

import asyncio
import secrets
import re
from copy import deepcopy
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .access_block import BLOCK_MESSAGES
from .browser import BrowserSession, Viewport
from .page_map import PageMap, PageMapBlock, PageMapItem, item_details
from .patterns import find_repeated_patterns
from .v2_model import ControlGroup, RepeatingBlock, first_words, serialize_page, word_excerpt
from .v3_graph import PageGraph, annotate_geometry, build_page_graph

V2_SESSION_TTL = timedelta(minutes=5)
COMPACT_TEXT_MIN_WORDS = 20
TRACKING_QUERY_KEYS = {"_gl", "fbclid", "gclid", "msclkid"}
PHRASE_WORD = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)?")


def _canonical_link_url(value: str) -> str:
    """Conservatively normalize a URL for stable session-local handles."""
    parsed = urlparse(value)
    query = urlencode([
        (key, item) for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.casefold().startswith("utm_") and key.casefold() not in TRACKING_QUERY_KEYS
    ], doseq=True)
    return urlunparse((parsed.scheme.casefold(), parsed.netloc.casefold(), parsed.path, parsed.params, query, parsed.fragment))


def _good_link_label(value: str) -> bool:
    value = " ".join((value or "").split())
    return bool(value and not re.fullmatch(
        r"(?:click here|read more|learn more|more|image|photo|picture|select|open|go|link|view)", value, re.I
    ))


def _clean_link_label(value: str) -> str:
    value = " ".join((value or "").split())
    match = re.fullmatch(r"select to navigate to\s+(.+)", value, re.I)
    return match.group(1).strip() if match else value


def _factor_repeated_phrases(markdown: str, *, media: dict[str, dict[str, Any]] | None = None,
                             max_phrases: int = 9,
                             phrases: dict[str, str] | None = None) -> str:
    """Replace repeated prose with indexes, optionally stable for the session.

    ``phrases`` is the session glossary (``~N`` -> phrase). Existing entries
    are reused without another glossary line; only newly allocated entries are
    announced in this response.
    """
    lines = markdown.splitlines()
    eligible = [
        index for index, line in enumerate(lines)
        if line.lstrip().startswith("- ")
        and "[block;" not in line
        and not line.lstrip().startswith(("- Shared:", "- Repeated items"))
    ]
    session_phrases = phrases if phrases is not None else {}
    existing = sorted(session_phrases.items(), key=lambda item: len(PHRASE_WORD.findall(item[1])), reverse=True)
    for reference, phrase in existing:
        if not phrase:
            continue
        pattern = re.compile(r"(?<![A-Za-z])" + r"\s+".join(map(re.escape, phrase.split())) + r"(?![A-Za-z])", re.I)
        for index in eligible:
            lines[index] = pattern.sub(reference, lines[index])

    occurrences: dict[tuple[str, ...], int] = {}
    spellings: dict[tuple[str, ...], str] = {}

    for index in eligible:
        text = re.sub(r"\[[^\]]+\]", " ", lines[index])
        words = list(PHRASE_WORD.finditer(text))
        runs: list[list[re.Match[str]]] = []
        current: list[re.Match[str]] = []
        for word in words:
            if current and text[current[-1].end():word.start()].strip():
                if len(current) >= 3:
                    runs.append(current)
                current = []
            current.append(word)
        if len(current) >= 3:
            runs.append(current)
        for run in runs:
            for size in range(3, min(8, len(run)) + 1):
                for start in range(len(run) - size + 1):
                    window = run[start:start + size]
                    phrase = text[window[0].start():window[-1].end()]
                    key = tuple(word.group(0).casefold() for word in window)
                    occurrences[key] = occurrences.get(key, 0) + 1
                    spellings.setdefault(key, phrase)

    candidates: list[tuple[int, int, tuple[str, ...]]] = []
    for key, count in occurrences.items():
        if count < 4:
            continue
        phrase_cost = len(key)
        reference_cost = 2  # conservative estimate for ~N
        glossary_cost = phrase_cost + reference_cost + 1
        estimated_saving = count * phrase_cost - count * reference_cost - glossary_cost
        if estimated_saving >= 1:
            candidates.append((estimated_saving, phrase_cost, key))
    candidates.sort(reverse=True)

    selected: list[tuple[str, str]] = []
    selected_keys: list[tuple[str, ...]] = []
    existing_keys = [tuple(word.casefold() for word in PHRASE_WORD.findall(phrase)) for _, phrase in existing]
    numeric_indexes = [int(reference[1:]) for reference, _ in existing if re.fullmatch(r"~\d+", reference)]
    next_index = max(numeric_indexes, default=0) + 1
    for _, _, key in candidates:
        if len(selected) >= max_phrases:
            break
        # Overlapping dictionary entries make decoding harder and usually
        # double-count the same saving. Keep the strongest one only.
        joined = " ".join(key)
        if any(joined in " ".join(other) or " ".join(other) in joined for other in [*existing_keys, *selected_keys]):
            continue
        reference = f"~{next_index}"
        next_index += 1
        phrase = spellings[key]
        pattern = re.compile(r"(?<![A-Za-z])" + r"\s+".join(map(re.escape, phrase.split())) + r"(?![A-Za-z])", re.I)
        replaced = 0
        for index in eligible:
            lines[index], count = pattern.subn(reference, lines[index])
            replaced += count
        if replaced < 4:
            continue
        selected.append((reference, phrase))
        selected_keys.append(key)
        session_phrases[reference] = phrase

    if media:
        replacements = [
            (reference, re.compile(r"(?<![A-Za-z])" + r"\s+".join(map(re.escape, phrase.split())) + r"(?![A-Za-z])", re.I))
            for reference, phrase in [*existing, *selected]
        ]
        for index in eligible:
            parts = lines[index].split(" · ")
            for part_index, part in enumerate(parts):
                media_match = re.search(r"\[(m\d+)\]", part)
                if not media_match or "…" not in part:
                    continue
                alt = " ".join((media.get(media_match.group(1), {}).get("alt") or "").split())
                if not alt:
                    continue
                for reference, pattern in replacements:
                    alt = pattern.sub(reference, alt)
                words = alt.split()
                preview = " ".join(words[:5]) + ("…" if len(words) > 5 else "")
                prefix = re.match(r"^(\s*-\s*)", part)
                handle_start = part.find(media_match.group(0))
                suffix = part[handle_start:]
                parts[part_index] = f"{prefix.group(1) if prefix else ''}{preview} {suffix}"
            lines[index] = " · ".join(parts)
    if selected:
        glossary = "[phrases: " + " · ".join(f"{reference}={phrase}" for reference, phrase in selected) + "]"
        insert_at = next((index + 1 for index, line in enumerate(lines) if line.startswith("[revision:")), 1)
        lines[insert_at:insert_at] = [glossary]
    return "\n".join(lines).rstrip() + "\n"


class V2SessionExpiredError(KeyError):
    pass


class V2SearchUnavailableError(RuntimeError):
    pass


class V2ConfirmationRequiredError(RuntimeError):
    pass


def _useful_image_alt(value: str) -> bool:
    value = " ".join((value or "").split())
    if not value or re.fullmatch(r"(?:loading|loading[.…]+|please wait)", value, re.I):
        return False
    if re.fullmatch(
        r"(?:image|photo|picture|thumbnail|icon|logo|spacer|banner|placeholder|zoom)(?:\s+image)?",
        value,
        re.I,
    ):
        return False
    return not bool(re.fullmatch(r"[^\s]+\.(?:avif|gif|jpe?g|png|svg|webp)", value, re.I))


@dataclass
class V2Page:
    id: str
    url: str
    title: str
    markdown: str = ""
    blocks: list[RepeatingBlock] = field(default_factory=list)
    sections: list[dict[str, str]] = field(default_factory=list)
    media: dict[str, dict[str, Any]] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)
    link_labels: dict[str, str] = field(default_factory=dict)
    text: dict[str, str] = field(default_factory=dict)
    controls: dict[str, dict[str, Any]] = field(default_factory=dict)
    forms: dict[str, dict[str, Any]] = field(default_factory=dict)
    control_groups: list[ControlGroup] = field(default_factory=list)
    page_map: PageMap = field(default_factory=PageMap)
    geometry: dict[str, Any] = field(default_factory=dict)
    navigation: dict[str, Any] = field(default_factory=dict)
    deferred: dict[str, dict[str, Any]] = field(default_factory=dict)
    deferred_keys: dict[str, str] = field(default_factory=dict)
    searches: dict[str, dict[str, Any]] = field(default_factory=dict)
    ax_tree: dict[str, Any] = field(default_factory=dict)
    page_graph: PageGraph | None = None
    access_block: str | None = None


@dataclass
class V2Session:
    id: str
    browser: Any
    page: V2Page
    revision: int
    last_activity_at: datetime
    next_link: int = 1
    next_block: int = 1
    next_item: int = 1
    next_text: int = 1
    next_media: int = 1
    next_expand: int = 1
    stable_links: dict[str, str] = field(default_factory=dict)
    stable_link_labels: dict[str, str] = field(default_factory=dict)
    link_ids_by_url: dict[str, str] = field(default_factory=dict)
    introduced_links: set[str] = field(default_factory=set)
    phrases: dict[str, str] = field(default_factory=dict)
    reload_suggested: set[str] = field(default_factory=set)
    pending_filter_evidence: tuple[str, dict[str, Any]] | None = None
    watch_capture_active: bool = False
    started_at: datetime | None = None
    watch_activity: str = "Opening page"


COLLECTION_PREVIEW_DEFER_CHARS = 6000
_COLLECTION_POSITION = re.compile(r"\b(?:list|slide|item)\s+(\d+)\s*(?:of|/)\s*(\d+)\b", re.I)


class V2SessionService:
    """Create compact, viewport-scoped pages without OCR."""

    def __init__(self, *, browser_factory: Callable[..., BrowserSession] = BrowserSession,
                 now: Callable[[], datetime] | None = None,
                 graph_enabled: bool = True, preserve_overlays: bool = False,
                 collection_preview: bool = False, collection_preview_defer: bool = True) -> None:
        self._browser_factory = browser_factory
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._graph_enabled = graph_enabled
        self._preserve_overlays = preserve_overlays
        self._collection_preview = collection_preview
        self._collection_preview_defer = collection_preview_defer
        self._sessions: dict[str, V2Session] = {}

    def _register_link(self, session: V2Session, href: str, label: str = "") -> str:
        href = _canonical_link_url(href)
        link_id = session.link_ids_by_url.get(href)
        if link_id is None:
            link_id = f"l{session.next_link}"
            session.next_link += 1
            session.link_ids_by_url[href] = link_id
            session.stable_links[link_id] = href
        current = session.stable_link_labels.get(link_id, "")
        label = _clean_link_label(label)
        if label and (not current or (_good_link_label(label) and not _good_link_label(current)) or len(label) > len(current)):
            session.stable_link_labels[link_id] = label
        return link_id

    @staticmethod
    def _ax_candidates(tree: dict[str, Any] | None) -> list[dict[str, str]]:
        """Return useful, de-duplicated semantic names from Chromium AXTree."""
        if not isinstance(tree, dict):
            return []
        roles = {"heading", "link", "article", "listitem", "image", "figure"}
        generic = {
            "link", "image", "photo", "picture", "button", "more", "next",
            "previous", "close", "menu", "navigation", "home", "search",
            "read more", "learn more", "view more", "skip to content",
        }
        candidates: list[dict[str, str]] = []
        seen: set[str] = set()
        for node in tree.get("nodes", []):
            if not isinstance(node, dict) or node.get("ignored"):
                continue
            role = " ".join(str(node.get("role") or "").split()).casefold()
            if role not in roles:
                continue
            name = " ".join(str(node.get("name") or "").split())
            if not name or len(name.split()) < 2 or len(name) > 240:
                continue
            if name.casefold() in generic:
                continue
            normalized = re.sub(r"[^a-z0-9]+", "", name.casefold())
            if len(normalized) < 8 or normalized in seen:
                continue
            seen.add(normalized)
            candidates.append({"name": name, "role": role})
        candidates.sort(key=lambda item: (0 if item["role"] == "heading" else 1, -len(item["name"])))
        return candidates

    @classmethod
    def _enrich_geometry_with_ax(
        cls, geometry: dict[str, Any], tree: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Annotate geometry nodes with conservative AX semantic matches."""
        candidates = cls._ax_candidates(tree)
        if not candidates:
            return geometry

        def normalized(value: str) -> str:
            return re.sub(r"[^a-z0-9]+", "", (value or "").casefold())

        def node_value(node: dict[str, Any]) -> str:
            return " ".join((
                node.get("contentText") or node.get("text") or node.get("label") or ""
            ).split())

        def visit(node: dict[str, Any]) -> None:
            value_norm = normalized(node_value(node))
            best: tuple[int, int, dict[str, str]] | None = None
            if value_norm:
                for candidate in candidates:
                    candidate_norm = normalized(candidate["name"])
                    if not candidate_norm:
                        continue
                    if candidate_norm == value_norm:
                        score = 3
                    elif len(candidate_norm) >= 12 and (
                        candidate_norm in value_norm or value_norm in candidate_norm
                    ):
                        score = 2
                    else:
                        continue
                    rank = (score, len(candidate_norm), candidate)
                    if best is None or rank[:2] > best[:2]:
                        best = rank
            if best is not None:
                node["ax_name"] = best[2]["name"]
                node["ax_role"] = best[2]["role"]
            for child in node.get("children", []):
                visit(child)

        visit(geometry)

        # Some component systems expose an article heading through AXTree but
        # omit the corresponding heading element from the simplified DOM map.
        # Match the article's long text context to the smallest geometry
        # container containing that text, then attach the heading as a
        # semantic fallback. This preserves DOM geometry/order and does not
        # inject unrelated AX-only navigation nodes.
        nodes_by_id = {
            str(node.get("id")): node
            for node in tree.get("nodes", [])
            if isinstance(node, dict) and node.get("id")
        }
        article_contexts: list[tuple[str, str]] = []

        def descendant_values(node_id: str, values: list[str], headings: list[str]) -> None:
            node = nodes_by_id.get(node_id)
            if not node:
                return
            role = " ".join(str(node.get("role") or "").split()).casefold()
            name = " ".join(str(node.get("name") or "").split())
            if name and role in {"heading", "statictext", "paragraph", "link"}:
                values.append(name)
            if name and role == "heading":
                headings.append(name)
            for child_id in node.get("children", []):
                descendant_values(str(child_id), values, headings)

        for ax_node in nodes_by_id.values():
            if " ".join(str(ax_node.get("role") or "").split()).casefold() != "article":
                continue
            names: list[str] = []
            headings: list[str] = []
            for child_id in ax_node.get("children", []):
                descendant_values(str(child_id), names, headings)
            context = next((name for name in names if len(name.split()) >= 12), "")
            if context and headings:
                article_contexts.append((headings[0], normalized(context[:260])))

        if article_contexts:
            geometry_nodes: list[dict[str, Any]] = []

            def collect_geometry(node: dict[str, Any]) -> None:
                tag = node.get("sourceTag") or node.get("tag") or ""
                if tag in {"article", "section", "div", "group"}:
                    geometry_nodes.append(node)
                for child in node.get("children", []):
                    collect_geometry(child)

            collect_geometry(geometry)

            def geometry_text(node: dict[str, Any]) -> str:
                values: list[str] = []
                own = node_value(node)
                if own:
                    values.append(own)
                for child in node.get("children", []):
                    child_value = geometry_text(child)
                    if child_value:
                        values.append(child_value)
                return " ".join(values)[:12000]

            for heading, context in article_contexts[:200]:
                if len(context) < 40:
                    continue
                matches: list[tuple[int, int, dict[str, Any]]] = []
                for candidate in geometry_nodes[:2000]:
                    candidate_text = normalized(geometry_text(candidate))
                    if context[:80] in candidate_text:
                        rect = (list(candidate.get("rect") or []) + [0, 0, 0, 0])[:4]
                        area = max(1, rect[2] * rect[3])
                        tag = candidate.get("sourceTag") or candidate.get("tag") or ""
                        matches.append((0 if tag == "article" else 1, area, candidate))
                if matches:
                    _, _, target = min(matches, key=lambda item: (item[0], item[1]))
                    if not target.get("ax_name"):
                        target["ax_name"] = heading
                        target["ax_role"] = "heading"

        return geometry

    async def _settle_after_hydration(self, browser: Any, hydration: Any) -> None:
        """Let late image/card layout shifts settle before geometry capture."""
        if isinstance(hydration, dict) and hydration.get("attempted") and hasattr(browser, "wait_for_content_settle"):
            await browser.wait_for_content_settle(
                timeout_ms=10_000, poll_ms=250, stable_polls=2
            )
        # Hydration may temporarily scroll through lazy regions. New page
        # renders must start at the human-visible top viewport; explicit user
        # scroll actions use a separate path and are not reset here.
        if hasattr(browser, "reset_viewport"):
            await browser.reset_viewport()

    async def _render(self, session: V2Session, url: str) -> V2Page:
        browser = session.browser
        if hasattr(browser, "access_block"):
            blocked = await browser.access_block()
            if blocked in BLOCK_MESSAGES:
                session.watch_activity = BLOCK_MESSAGES[blocked]
                return V2Page(f"p{session.revision}", url, "Access blocked", access_block=blocked)
        geometry = await browser.content_geometry(max_nodes=5000)
        # AXTree is captured once per rendered revision and used only as a
        # semantic fallback. Geometry still controls ordering and visibility.
        ax_tree: dict[str, Any] = {}
        if hasattr(browser, "accessibility_tree"):
            try:
                ax_tree = await browser.accessibility_tree(max_nodes=10_000)
            except Exception:
                # Accessibility is an optional Chromium signal; a page must
                # remain browseable when CDP accessibility is unavailable.
                ax_tree = {}
        geometry = self._enrich_geometry_with_ax(geometry, ax_tree)
        # V3 keeps a bounded multi-relational graph over the existing
        # geometry/AX evidence. The API can disable this for a clean V2
        # baseline while direct service users retain the graph by default.
        page_graph = None
        if self._graph_enabled:
            page_graph = build_page_graph(geometry, ax_tree, max_nodes=5000)
            annotate_geometry(geometry, page_graph)
        atoms = await browser.visible_content_atoms()
        title = await browser.title()
        links = await browser.visible_links()
        navigation_links = await browser.navigation_links() if hasattr(browser, "navigation_links") else []
        controls: dict[str, dict[str, Any]] = {}
        seen_control_targets: set[str] = set()
        for control in await browser.sampled_accordion_controls():
            # bN is reserved for expandable/disclosure content. Tabs and
            # carousel slide selectors cannot be expanded through this API.
            if control.get("kind", "disclosure") != "disclosure":
                continue
            if (not control.get("in_content", True) or control.get("filter_context") or control.get("landmark") in {"nav", "footer"}
                    or control.get("href") or control.get("raw_href")):
                continue
            control_rect = (list(control.get("rect") or []) + [0, 0, 0, 0])[:4]
            if ("".join(ch for ch in control.get("label", "").casefold() if ch.isalnum())
                    == "".join(ch for ch in title.casefold() if ch.isalnum())):
                # Some CMSs expose the page shell itself as a data-view toggle.
                # It is not useful as a disclosure when the page title is the
                # only label and the toggle spans the whole content column.
                continue
            target = control.get("content_target") or ""
            if target and target in seen_control_targets:
                continue
            if target:
                seen_control_targets.add(target)
            control_id = f"b{len(controls) + 1}"
            entry = {
                "id": control_id,
                "label": control["label"],
                "selector": control["selector"],
                "kind": control.get("kind", "disclosure"),
                "rect": control.get("rect", [0, 0, 0, 0]),
            }
            # Render a compact preview of collapsed, content-bearing panels.
            # The full text remains available through bN/tN; this gives the
            # model useful facts such as dimensions without another call.
            if len([item for item in controls.values() if item.get("preview")]) < 30:
                try:
                    preview = await browser.disclosure_text(control["selector"])
                except Exception:
                    preview = ""
                if preview and control.get("expanded") != "true":
                    entry["preview"] = preview
            controls[control_id] = entry
        forms: dict[str, dict[str, Any]] = {}
        for form in await browser.visible_forms():
            form_id = f"f{len(forms) + 1}"
            forms[form_id] = {**form, "id": form_id, "values": {}}
        searches: dict[str, dict[str, Any]] = {}
        if hasattr(browser, "search_controls"):
            for search_id, search in enumerate(await browser.search_controls(), start=1):
                searches[f"q{search_id}"] = {**search, "id": f"q{search_id}"}
        current_link_ids: set[str] = set()
        for link in links:
            current_link_ids.add(self._register_link(session, link["href"], link["label"]))

        navigation_items: list[dict[str, Any]] = []
        seen_navigation: set[tuple[str, str]] = set()
        current_location = urlparse(url)
        for link in navigation_links[:250]:
            label = " ".join((link.get("label") or "").split())
            href = link.get("href") or ""
            if not href or not _good_link_label(label):
                continue
            target_location = urlparse(href)
            if (target_location.fragment
                    and target_location.netloc.casefold() == current_location.netloc.casefold()
                    and target_location.path.rstrip("/") == current_location.path.rstrip("/")):
                # In-page tables of contents are content structure, not
                # global routes. Their headings and anchors remain in geometry.
                continue
            link_id = self._register_link(session, href, label)
            current_link_ids.add(link_id)
            key = (link_id, label.casefold())
            if key in seen_navigation:
                continue
            seen_navigation.add(key)
            navigation_items.append({
                "label": label, "link_id": link_id, "depth": max(0, int(link.get("depth", 0))),
                "visible": bool(link.get("visible", False)),
            })

        utility = re.compile(
            r"^(?:account|create account|article|talk|view source|view history|basket|bag|cart|contact|delivery|help|login|log in|register|search|store finder|track(?: order)?)$",
            re.I,
        )
        top_navigation: list[dict[str, Any]] = []
        seen_top: set[str] = set()
        current_host = urlparse(url).netloc.casefold()
        for item in navigation_items:
            target = session.stable_links[item["link_id"]]
            target_host = urlparse(target).netloc.casefold()
            label = item["label"]
            if (not item["visible"] or item["link_id"] in seen_top or target_host not in {"", current_host}
                    or len(label) > 40 or len(label.split()) > 5
                    or (utility.fullmatch(label)
                        and not (label.casefold() == "search" and not session.page.searches))):
                continue
            seen_top.add(item["link_id"])
            top_navigation.append(item)
            if len(top_navigation) >= 12:
                break
        navigation = {"id": "n1", "top": top_navigation, "items": navigation_items} if navigation_items else {}

        # The map needs link IDs at their rendered location. visible_links()
        # only samples a viewport, while the geometry map can contain a full
        # product grid, so index meaningful in-content anchors from the map too.
        href_ids = dict(session.link_ids_by_url)

        def index_geometry_links(node: dict[str, Any]) -> None:
            href = node.get("href") or ""
            label = " ".join((node.get("label") or node.get("text") or "").split())
            if href:
                canonical = _canonical_link_url(href)
                link_id = href_ids.get(canonical)
                if link_id is None:
                    link_id = self._register_link(session, href, label or href)
                    href_ids[canonical] = link_id
                elif label:
                    self._register_link(session, href, label)
                node["link_id"] = link_id
                current_link_ids.add(link_id)
            for child in node.get("children", []):
                index_geometry_links(child)

        index_geometry_links(geometry)

        media: dict[str, dict[str, Any]] = {}
        media_ids_by_key: dict[str, str] = {}

        def register_media(raw_media: dict[str, Any]) -> str:
            source = raw_media.get("source") or ""
            if source.casefold().startswith(("data:", "blob:")):
                source = ""
            alt = " ".join((raw_media.get("alt") or "").split())
            key = source or f"{raw_media.get('type', 'media')}:{alt}:{raw_media.get('width', 0)}x{raw_media.get('height', 0)}"
            media_id = media_ids_by_key.get(key)
            if media_id is None:
                if len(media) >= 200:
                    return ""
                media_id = f"m{session.next_media}"
                session.next_media += 1
                media_ids_by_key[key] = media_id
                media[media_id] = {
                    key: value for key, value in {**raw_media, "source": source, "alt": alt}.items()
                    if key != "id"
                }
            return media_id

        def index_geometry_media(node: dict[str, Any]) -> None:
            tag = node.get("sourceTag") or node.get("tag") or ""
            alt = node.get("label") or ""
            if tag == "img" and _useful_image_alt(alt):
                rect = (list(node.get("rect") or []) + [0, 0, 0, 0])[:4]
                node["media_id"] = register_media({
                    "type": "img",
                    "alt": alt,
                    "source": node.get("mediaSource") or "",
                    "width": rect[2],
                    "height": rect[3],
                })
            for child in node.get("children", []):
                index_geometry_media(child)

        index_geometry_media(geometry)
        for raw_media in await browser.visible_media():
            if raw_media.get("type") == "img" and not _useful_image_alt(raw_media.get("alt") or ""):
                continue
            register_media(raw_media)

        blocks: list[RepeatingBlock] = []
        control_groups: list[ControlGroup] = []
        page_map = PageMap()
        filter_labels: list[str] = []
        navigation_count = 0
        for raw in await browser.page_map_blocks():
            block_id = f"g{session.next_block}"
            session.next_block += 1
            region = raw.get("region", "other")
            if raw.get("kind") == "menu":
                navigation_count += len(raw.get("items", []))
                continue
            if raw.get("kind") == "options":
                if region in {"main", "sidebar", "form"}:
                    label = (raw.get("label") or "Filters").removeprefix("Search ")
                    if label not in filter_labels:
                        filter_labels.append(label)
                continue
            if region in {"footer", "navigation"}:
                continue
            map_items: list[PageMapItem] = []
            for raw_item in raw.get("items", []):
                item_id = f"i{session.next_item}"
                session.next_item += 1
                actions = []
                for action in raw_item.get("actions", []):
                    action_id = href_ids.get(_canonical_link_url(action.get("href", ""))) or next((candidate for candidate, label in session.stable_link_labels.items() if label.casefold() == action.get("label", "").casefold()), None)
                    if action_id:
                        current_link_ids.add(action_id)
                        actions.append({"id": action_id, "label": action["label"]})
                rect = tuple(raw_item.get("rect", [0, 0, 0, 0]))
                map_items.append(PageMapItem(item_id, block_id, raw_item.get("label", ""), raw_item.get("text", ""), raw_item.get("state", "offscreen"), raw_item.get("fields", []), rect, actions, raw_item.get("metadata", {})))
            if not map_items or not any(item.visible for item in map_items) or set(raw.get("fields", [])) <= {"actions"}:
                continue
            expand_id = None
            if any(not item.visible for item in map_items):
                expand_id = f"x{session.next_expand}"
                session.next_expand += 1
            map_block = PageMapBlock(block_id, raw.get("kind", "repeating_block"), raw.get("label") or "Repeated items", raw.get("fields", []), map_items, expand_id)
            page_map.add_block(map_block)
            visible_items = [item_details(item) for item in map_block.visible_items]
            deferred_index = []
            if map_block.kind == "repeating_block" and "price" in map_block.fields and map_block.count <= 100:
                deferred_index = [(item.id, item.label) for item in map_block.deferred_items]
            blocks.append(RepeatingBlock(block_id, map_block.label, map_block.count, map_block.fields, visible_items, expand_id, deferred_index))

        if navigation_count:
            control_groups.append(ControlGroup("m1", "Main menu", [f"{navigation_count} routes"], "menu"))
        if filter_labels:
            control_groups.append(ControlGroup("f1", "Filters", filter_labels[:10], "filters"))

        sections: list[dict[str, str]] = []
        current: dict[str, str] | None = None
        text_handles: dict[str, str] = {}
        for atom in atoms:
            text = atom["text"]
            if len(text.split()) > 40:
                text_id = f"t{session.next_text}"
                session.next_text += 1
                text_handles[text_id] = text
                text = f"{first_words(text)}… [text:{text_id}; words:{len(atom['text'].split())}]"
            if atom.get("level"):
                if current:
                    sections.append(current)
                current = {"id": f"s{len(sections) + 1}", "kind": "section", "label": text, "summary": ""}
            elif current is None:
                current = {"id": "s1", "kind": "section", "label": "Page content", "summary": text[:180]}
            else:
                current["summary"] = (current["summary"] + " " + text).strip()[:240]
        if current:
            sections.append(current)
        if any("price" in block.fields and block.visible_items for block in page_map.blocks.values()) and sections:
            summary = sections[0].get("summary", "").split("Product List", maxsplit=1)[0].strip()
            sections = [{**sections[0], "summary": summary}] if summary else []
        return V2Page(f"p{session.revision}", url, title, "", blocks, sections, media,
                      {link_id: session.stable_links[link_id] for link_id in current_link_ids},
                      {link_id: session.stable_link_labels.get(link_id, "") for link_id in current_link_ids}, text_handles,
                      controls, forms, control_groups, page_map, geometry, navigation, {}, {}, searches, ax_tree, page_graph)

    def _markdown(self, session: V2Session) -> str:
        if session.page.access_block:
            reason = BLOCK_MESSAGES[session.page.access_block]
            return (f"[blocked] {reason}\n\n[session:{session.id}]\n"
                    f"[page:{session.page.id}]\n[revision:{session.revision}]\n")
        return self._projection_markdown(session)

    async def _prepare_navigation(self, browser) -> None:
        """Do not wait for content or interact with a known access challenge."""
        probe = getattr(browser, "access_block", None)
        if probe and await probe():
            return
        if not self._preserve_overlays:
            await browser.dismiss_transient_overlays()
        elif hasattr(browser, "reject_optional_cookies"):
            await browser.reject_optional_cookies()
        if hasattr(browser, "wait_for_content_settle"):
            state = await browser.wait_for_content_settle(timeout_ms=60_000, poll_ms=250, stable_polls=3)
            if isinstance(state, dict) and state.get("access_block"):
                return
        if probe and await probe():
            return
        if self._preserve_overlays and hasattr(browser, "reject_optional_cookies"):
            await browser.reject_optional_cookies()
        hydration = await browser.hydrate_lazy_content()
        await self._settle_after_hydration(browser, hydration)
        if hasattr(browser, "force_same_tab"):
            await browser.force_same_tab()

    async def create(self, *, url: str, viewport: Viewport | None = None) -> tuple[V2Session, str]:
        browser = self._browser_factory(viewport=viewport) if viewport else self._browser_factory()
        session = None
        try:
            await browser.open()
            now = self._now()
            session = V2Session(f"s_{secrets.token_urlsafe(9)}", browser, V2Page("", url, "", ""), 1, now,
                                started_at=now)
            self._sessions[session.id] = session
            final_url = await browser.navigate(url)
            await self._prepare_navigation(browser)
            session.page = await self._render(session, final_url)
            if not session.page.access_block and hasattr(browser, "reset_viewport"):
                await browser.reset_viewport()
            session.last_activity_at = self._now()
            if not session.page.access_block:
                session.watch_activity = "Opened page"
            return session, self._markdown(session)
        except (Exception, asyncio.CancelledError):
            if session is not None:
                self._sessions.pop(session.id, None)
            await browser.close()
            raise

    def active_sessions(self) -> list[V2Session]:
        cutoff = self._now() - V2_SESSION_TTL
        return [session for session in self._sessions.values() if session.last_activity_at > cutoff]

    async def get(self, session_id: str, page_id: str | None = None, *, touch: bool = True) -> V2Session:
        session = self._sessions.get(session_id)
        if session is None or self._now() - session.last_activity_at >= V2_SESSION_TTL:
            if session is not None:
                await self.delete(session_id)
            raise V2SessionExpiredError(session_id)
        if page_id is not None and session.page.id != page_id:
            raise ValueError("PAGE_NOT_CURRENT")
        if touch:
            session.last_activity_at = self._now()
        return session

    async def refresh_after_action(self, session: V2Session) -> str:
        """Rebuild handles after an interaction changes the browser state."""
        browser = session.browser
        probe = getattr(browser, "access_block", None)
        if self._preserve_overlays and hasattr(browser, "reject_optional_cookies") and not (probe and await probe()):
            await browser.reject_optional_cookies()
        session.revision += 1
        session.page = await self._render(session, browser.page.url)
        return self._markdown(session)

    async def follow(self, session_id: str, page_id: str, link_id: str) -> tuple[V2Session, str]:
        session = await self.get(session_id, page_id)
        try:
            target = session.stable_links.get(link_id) or session.page.links[link_id]
        except KeyError as error:
            raise KeyError("UNKNOWN_ELEMENT_ID") from error
        parsed = urlparse(target)
        # Keep query strings, fragments, and URL credentials out of the viewer.
        destination = f"{parsed.scheme}://{parsed.hostname}{parsed.path}" if parsed.hostname else "link"
        session.watch_activity = f"Following {destination[:160]}"
        final_url = await session.browser.navigate(target)
        await self._prepare_navigation(session.browser)
        session.revision += 1
        session.page = await self._render(session, final_url)
        if not session.page.access_block and hasattr(session.browser, "reset_viewport"):
            await session.browser.reset_viewport()
        return session, self._markdown(session)

    async def site_search(self, session_id: str, page_id: str, search_id: str, query: str) -> tuple[V2Session, str]:
        """Execute a registered site search and render its resulting page."""
        session = await self.get(session_id, page_id)
        query = " ".join((query or "").split())
        if not query or len(query) > 300:
            raise ValueError("INVALID_SEARCH_QUERY")
        try:
            control = session.page.searches[search_id]
        except KeyError as error:
            raise KeyError("UNKNOWN_ELEMENT_ID") from error
        session.watch_activity = f"Searching site for “{query[:100]}”"
        try:
            result = await session.browser.execute_search(control, query)
        except Exception as error:
            raise V2SearchUnavailableError("SEARCH_UNAVAILABLE") from error
        if result.get("access_block"):
            session.revision += 1
            session.page = await self._render(session, result.get("url") or session.browser.page.url)
            return session, self._markdown(session)
        if not result.get("changed"):
            raise V2SearchUnavailableError("SEARCH_NO_RESULT_CHANGE")
        final_url = result.get("url") or session.page.url
        if self._preserve_overlays:
            if hasattr(session.browser, "reject_optional_cookies"):
                await session.browser.reject_optional_cookies()
        else:
            await session.browser.dismiss_transient_overlays()
        hydration = await session.browser.hydrate_lazy_content()
        await self._settle_after_hydration(session.browser, hydration)
        if hasattr(session.browser, "force_same_tab"):
            await session.browser.force_same_tab()
        session.revision += 1
        session.page = await self._render(session, final_url)
        if hasattr(session.browser, "reset_viewport"):
            await session.browser.reset_viewport()
        return session, self._markdown(session)

    async def expand(self, session_id: str, page_id: str, handle_id: str, *, offset: int = 0, limit: int = 10) -> str:
        session = await self.get(session_id, page_id)
        block = session.page.page_map.block_for_expansion(handle_id)
        if block is None:
            raise KeyError("UNKNOWN_ELEMENT_ID")
        items = block.items[offset:offset + min(limit, 50)]
        result = RepeatingBlock(block.id, block.label, block.count, block.fields,
                                [item_details(item) for item in items],
                                handle_id if offset + len(items) < block.count else None)
        return serialize_page(title=block.label, session_id=session.id, page_id=session.page.id, revision=session.revision,
                              expires_at=(session.last_activity_at + V2_SESSION_TTL).isoformat(), blocks=[result])

    async def items(self, session_id: str, page_id: str, item_ids: list[str]) -> str:
        session = await self.get(session_id, page_id)
        if not item_ids or len(item_ids) > 20:
            raise ValueError("item request must contain 1-20 IDs")
        lines: list[str] = []
        for item_id in item_ids:
            try:
                item = session.page.page_map.items[item_id]
            except KeyError as error:
                raise KeyError("UNKNOWN_ELEMENT_ID") from error
            block = session.page.page_map.blocks[item.block_id]
            details = item_details(item)
            lines.extend((f"## {item.label} [item:{item.id}; block:{block.id}]", ""))
            for key in ("offer", "price", "was", "variants", "rating", "availability"):
                if details.get(key):
                    lines.append(f"- {key.title()}: {details[key]}")
            for action in details.get("actions", []):
                lines.append(f"- {action['label']} [link:{action['id']}]")
            if len(lines) and lines[-1] != "":
                lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    async def text_range(self, session_id: str, page_id: str, text_id: str, *, start_word: int = 0, word_count: int = 100) -> str:
        session = await self.get(session_id, page_id)
        try:
            text = session.page.text[text_id]
        except KeyError as error:
            raise KeyError("UNKNOWN_ELEMENT_ID") from error
        excerpt, start, end, total = word_excerpt(text, start_word, min(word_count, 100))
        return f"{excerpt}\n\n[{text_id};w:{start}-{max(start, end - 1)}/{total}]\n"

    @staticmethod
    def _visible_geometry(node: dict[str, Any]) -> dict[str, Any]:
        clone = deepcopy(node)

        def visit(current: dict[str, Any]) -> None:
            if current.get("state") in {"above_viewport", "below_viewport"}:
                current["state"] = "visible"
            for child in current.get("children", []):
                visit(child)

        visit(clone)
        return clone

    def _resolve_deferred(self, session: V2Session, token: str) -> str:
        match = re.fullmatch(r"(x\d+)(?:\((all|\d+,\d+)\))?", token)
        if not match:
            raise ValueError("invalid deferred selector")
        handle_id, selector = match.groups()
        payload = session.page.deferred.get(handle_id)
        if payload is None:
            block = session.page.page_map.block_for_expansion(handle_id)
            if block is None:
                raise KeyError("UNKNOWN_ELEMENT_ID")
            if selector == "all":
                start, count = 0, block.count
            elif selector:
                start, count = map(int, selector.split(","))
            else:
                start, count = len(block.visible_items), 10
            if count < 1 or (selector != "all" and count > 500) or start < 0 or start >= block.count:
                raise ValueError("deferred range must address 1-500 existing items")
            selected = block.items[start:start + count]
            lines = [f"## {block.label} [{token}; items:{start}-{start + len(selected) - 1}/{block.count}]", ""]
            for item in selected:
                details = item_details(item)
                facts = [details.get(key, "") for key in ("offer", "label", "price", "was", "variants")]
                lines.append(f"- {' · '.join(value for value in facts if value)}")
            return "\n".join(lines).rstrip() + "\n"

        label = payload.get("label") or "Deferred content"
        if payload["kind"] == "section":
            if selector not in {None, "all"}:
                raise ValueError("section handles do not accept item ranges")
            nodes = [self._visible_geometry(node) for node in payload.get("nodes", [])]
            root = {"tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible",
                    "rect": [0, 0, 1, 1], "children": nodes}
            return self._projection_markdown(
                session, tree_override=root, reveal_offscreen=True, fragment_title=f"{label} [{handle_id}]",
                include_chrome=False, max_items=100,
            )

        kind = payload["kind"]
        members = payload.get("rows", []) if kind in {"table_rows", "collection_rows"} else payload.get("members", [])
        if selector == "all":
            start, count = 0, len(members)
        elif selector:
            start, count = map(int, selector.split(","))
        else:
            start, count = int(payload.get("shown", 0)), 10
        if count < 1 or (selector != "all" and count > 500) or start < 0 or start >= len(members):
            raise ValueError("deferred range must address 1-500 existing items")
        if kind == "collection_rows":
            selected_rows = members[start:start + count]
            end = start + len(selected_rows)
            return "\n".join([
                f"## {label} [{handle_id};items:{start}-{end - 1}/{len(members)}]",
                "", *payload.get("shared", []), *selected_rows,
            ]).rstrip() + "\n"
        if payload["kind"] == "table_rows":
            selected_rows = members[start:start + count]
            end = start + len(selected_rows)
            lines = [f"## {label} [{handle_id};items:{start}-{end - 1}/{len(members)}]", ""]
            for row in selected_rows:
                if len(row) > 1:
                    lines.append(f"- {row[0]}: {' · '.join(row[1:])}")
                elif row:
                    lines.append(f"- {row[0]}")
            return "\n".join(lines).rstrip() + "\n"
        selected = [self._visible_geometry(member) for member in members[start:start + count]]
        root = {
            "tag": "section", "sourceTag": "section", "label": "", "text": "", "state": "visible",
            "rect": [0, 0, 1, 1], "children": selected,
            "repeat": {"items": len(selected), "indexes": list(range(len(selected))),
                       "core": payload.get("core") or ["text"]},
        }
        end = start + len(selected)
        return self._projection_markdown(
            session, tree_override=root, reveal_offscreen=True,
            fragment_title=f"{label} [{handle_id};items:{start}-{end - 1}/{len(members)}]",
            include_chrome=False, max_items=max(12, len(selected)),
        )

    @staticmethod
    def _merge_scroll_handles(previous: V2Page, current: V2Page) -> None:
        """Keep handles addressable when only the viewport, not the page, changes."""
        current.text = {**previous.text, **current.text}
        current.media = {**previous.media, **current.media}
        current.links = {**previous.links, **current.links}
        current.link_labels = {**previous.link_labels, **current.link_labels}
        current.deferred = {**previous.deferred, **current.deferred}
        current.deferred_keys = {**current.deferred_keys, **previous.deferred_keys}
        current.page_map.blocks = {**previous.page_map.blocks, **current.page_map.blocks}
        current.page_map.items = {**previous.page_map.items, **current.page_map.items}
        current.page_map.expansions = {**previous.page_map.expansions, **current.page_map.expansions}

        def merge_id_maps(prefix: str, old: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
            merged = dict(old)
            used = set(merged)
            next_id = max((int(handle.removeprefix(prefix)) for handle in used if handle.startswith(prefix) and handle.removeprefix(prefix).isdigit()), default=0) + 1
            for handle, value in new.items():
                if handle not in used:
                    merged[handle] = value
                    used.add(handle)
                    continue
                replacement = f"{prefix}{next_id}"
                while replacement in used:
                    next_id += 1
                    replacement = f"{prefix}{next_id}"
                copied = dict(value)
                copied["id"] = replacement
                merged[replacement] = copied
                used.add(replacement)
                next_id += 1
            return merged

        current.controls = merge_id_maps("b", previous.controls, current.controls)
        current.forms = merge_id_maps("f", previous.forms, current.forms)
        current.searches = merge_id_maps("q", previous.searches, current.searches)

    async def scroll(self, session_id: str, page_id: str) -> tuple[V2Session, str]:
        """Advance one viewport without invalidating handles from this page."""
        session = await self.get(session_id, page_id)
        result = await session.browser.scroll_viewport()
        if not result.get("moved"):
            return session, "## Scroll\n\nEnd of page.\n"
        previous = session.page
        session.page = await self._render(session, session.page.url)
        self._merge_scroll_handles(previous, session.page)
        markdown = self._projection_markdown(
            session, viewport_band=True, fragment_title="Next viewport [scroll]", include_chrome=False,
        ).rstrip()
        if not result.get("at_end"):
            markdown += "\n\nContinue [scroll]"
        return session, markdown + "\n"

    async def resolve(self, session_id: str, page_id: str, handle_ids: list[str]) -> str:
        """Resolve several text, link, media, or control handles in one call."""
        session = await self.get(session_id, page_id)
        if not handle_ids or len(handle_ids) > 20:
            raise ValueError("resolve request must contain 1-20 IDs")
        if "scroll" in handle_ids:
            if handle_ids != ["scroll"]:
                raise ValueError("scroll must be resolved alone")
            session.watch_activity = "Scrolling down"
            _, markdown = await self.scroll(session_id, page_id)
            return markdown
        lines = ["## Resolved", ""]
        for handle_id in handle_ids:
            if re.fullmatch(r"x\d+(?:\((?:all|\d+,\d+)\))?", handle_id):
                lines.append(self._resolve_deferred(session, handle_id).rstrip())
            elif handle_id in session.page.text:
                excerpt, start, end, total = word_excerpt(session.page.text[handle_id], 0, 100)
                lines.append(f"- [{handle_id}] {excerpt}{'…' if end < total else ''} [{handle_id};w:{start}-{max(start, end - 1)}/{total}]")
            elif handle_id in session.page.links or handle_id in session.stable_links:
                label = session.stable_link_labels.get(handle_id) or session.page.link_labels.get(handle_id, "")
                target = session.stable_links.get(handle_id) or session.page.links[handle_id]
                lines.append(f"- [{handle_id}] {label + ' — ' if label else ''}{target}")
            elif handle_id in session.page.media:
                media = session.page.media[handle_id]
                meta = f"alt: {media.get('alt') or '(none)'} · {media.get('width', 0)}×{media.get('height', 0)}"
                source = f" · {media['source']}" if media.get("source") else ""
                lines.append(f"- [{handle_id}] {meta}{source}")
            elif handle_id in session.page.controls:
                lines.append(f"- [{handle_id}] {session.page.controls[handle_id]['label']}")
            else:
                raise KeyError("UNKNOWN_ELEMENT_ID")
        return "\n".join(lines) + "\n"

    async def product_link_search(self, session: V2Session, query: str) -> str:
        """Recover product links whose display name and URL split the query terms."""
        terms = set(re.findall(r"\w+", query.casefold()))
        if len(terms) < 3 or getattr(session.browser, "page", None) is None:
            return ""
        links = await session.browser.page.evaluate("""() => {
            const primary = [], fallback = [];
            for (const a of document.querySelectorAll('a[href*="/products/"]')) {
                const bucket = a.closest('main,[role=main]') ? primary : fallback;
                if (bucket.length >= 500) continue;
                bucket.push([a.href, (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 140)]);
                if (primary.length === 500 && fallback.length === 500) break;
            }
            return [primary, fallback];
        }""")
        matches = {}
        host = urlparse(session.page.url).netloc
        for candidates in links:
            for href, label in candidates:
                target = urlparse(href)
                if target.scheme not in {"http", "https"} or target.netloc != host:
                    continue
                slug = target.path.rstrip("/").rsplit("/", 1)[-1]
                tokens = set(re.findall(r"\w+", f"{label} {slug}".casefold()))
                matched = len(terms & tokens)
                if matched >= 3 and matched / len(terms) >= .8:
                    key = _canonical_link_url(href)
                    previous = matches.get(key)
                    if previous is None or (matched, bool(label)) > (previous[0], bool(previous[1])):
                        matches[key] = (matched, label, slug)
            if matches:
                break
        lines = []
        for href, (_, label, slug) in sorted(matches.items(), key=lambda item: -item[1][0])[:5]:
            handle = self._register_link(session, href, label or slug)
            lines.append(f"- {label or slug} [{handle}] · {slug}")
        return "Product link matches\n" + "\n".join(lines) + "\n" if lines else ""

    async def section_search(self, session: V2Session, query: str) -> str:
        """Find an on-page heading and the first paragraph it introduces."""
        page = getattr(session.browser, "page", None)
        if page is None:
            return ""
        rows = await page.evaluate(r"""() => {
            const root = document.querySelector('main,[role=main],article') || document.body;
            const stack = [], rows = [];
            const clean = text => text.replace(/\s+/g, ' ').trim();
            let current;
            for (const el of root.querySelectorAll('h1,h2,h3,h4,h5,h6,p')) {
                if (el.closest('nav,aside,footer,[aria-hidden=true]') ||
                    !el.checkVisibility({checkVisibilityCSS:true})) continue;
                if (el.tagName === 'P') {
                    if (current && !current.text) current.text = clean(el.innerText).slice(0, 4000);
                    continue;
                }
                const level = Number(el.tagName.slice(1));
                const heading = el.cloneNode(true);
                heading.querySelectorAll('button,.mw-editsection,[aria-hidden=true]').forEach(node => node.remove());
                const title = clean(heading.textContent);
                if (!title) continue;
                while (stack.length && stack.at(-1).level >= level) stack.pop();
                current = {title, level, parents: stack.map(row => row.title), text:''};
                stack.push(current);
                rows.push(current);
                if (rows.length >= 400) break;
            }
            return rows;
        }""")
        def tokens(value):
            return set(re.findall(r"\w+", value.casefold()))

        normalized = " ".join(query.casefold().split())
        query_terms = tokens(query) - {"section", "edit", "the", "in", "under", "of"}
        page_terms = tokens(session.page.title)
        matches = []
        for row in rows:
            title = row["title"]
            if not row["text"]:
                continue
            exact = title.casefold() == normalized
            heading_terms = tokens(title)
            context_terms = page_terms | tokens(" ".join(row["parents"])) | heading_terms
            if exact or (heading_terms and heading_terms <= query_terms <= context_terms
                         and (len(heading_terms) >= 2 or len(query_terms) > 1)):
                matches.append((exact, len(heading_terms), row))
        if not matches:
            return ""
        matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
        lines = ["Local sections" if matches[0][0] else "Local sections (partial match)"]
        related = {}
        for _, _, row in matches[:3]:
            title = row["title"]
            text = row["text"]
            handle = next((key for key, value in session.page.text.items() if value == text), "")
            if not handle:
                handle = f"t{session.next_text}"
                session.next_text += 1
                session.page.text[handle] = text
            excerpt, *_ = word_excerpt(text, 0, 45)
            breadcrumb = " → ".join([*row["parents"][-2:], title]).replace("[", "&#91;")
            lines.extend((f"- {breadcrumb} [{handle}]", f"  {excerpt.replace('[', '&#91;')}"))
            for key, label in session.page.link_labels.items():
                if label.casefold() == title.casefold() and "#" not in session.page.links.get(key, ""):
                    related[key] = label
        if related:
            lines.append("Related links (leave this page)")
            lines.extend(f"- {label.replace('[', '&#91;')} [{key}]" for key, label in list(related.items())[:2])
        return "\n".join(lines) + "\n"

    async def text_search(self, session_id: str, page_id: str, query: str) -> str:
        """Search the complete stored page model, including offscreen text and metadata."""
        session = await self.get(session_id, page_id)
        query = " ".join(query.split())
        if not query or len(query) > 120:
            raise ValueError("query must contain 1-120 characters")
        needle = query.casefold()

        entries: dict[str, dict[str, Any]] = {}

        def add(
            value: str,
            *,
            handle: str = "",
            searchable: str = "",
            node: dict[str, Any] | None = None,
            parents: tuple[dict[str, Any], ...] = (),
        ) -> None:
            value = " ".join((value or "").split())
            if not value:
                return
            key = value.casefold()
            haystack = " ".join((value, searchable)).casefold()
            current = entries.get(key)
            priority = 4 * int(node is not None) + int(bool(handle)) + int(handle.startswith("t"))
            current_priority = (
                4 * int(bool(current and current.get("node")))
                + int(bool(current and current["handle"]))
                + int(bool(current and current["handle"].startswith("t")))
            )
            if current is None or priority > current_priority:
                entries[key] = {
                    "value": value,
                    "handle": handle,
                    "haystack": haystack,
                    "node": node,
                    "parents": parents,
                }
            else:
                current["haystack"] = " ".join((current["haystack"], haystack))

        for text_id, value in session.page.text.items():
            add(value, handle=text_id)

        text_ids_by_value = {value.casefold(): text_id for text_id, value in session.page.text.items()}

        def visit(node: dict[str, Any], parents: tuple[dict[str, Any], ...] = ()) -> None:
            tag = node.get("sourceTag") or node.get("tag") or ""
            value = node.get("contentText") or node.get("label") or node.get("text") or ""
            value = " ".join(value.split())
            handle = (node.get("media_id") if tag == "img" else node.get("link_id")) or ""
            if not handle:
                handle = text_ids_by_value.get(value.casefold(), "")
            add(value, handle=handle, node=node, parents=parents)
            for child in node.get("children", []):
                visit(child, (*parents, node))

        visit(session.page.geometry)
        add(session.page.title)
        for link_id, url in session.page.links.items():
            add(session.page.link_labels.get(link_id) or unquote(urlparse(url).path), handle=link_id, searchable=url)
        for media_id, media in session.page.media.items():
            add(media.get("alt") or "", handle=media_id, searchable=media.get("source") or "")
        for control_id, control in session.page.controls.items():
            add(control.get("label") or "", handle=control_id)
        for form_id, form in session.page.forms.items():
            add(form.get("label") or "", handle=form_id)
            for field in form.get("fields", []):
                add(field.get("label") or "", handle=form_id)
                for option in field.get("options", []):
                    add(option.get("label") or "", handle=form_id)

        matches = [entry for entry in entries.values() if needle in entry["haystack"]]
        if not matches:
            return f"## Search: {query}\n\nNo matching page content.\n"

        def match_start(value: str) -> int:
            position = value.casefold().find(needle)
            return len(value[:max(0, position)].split())

        def ensure_text_handle(entry: dict[str, Any]) -> str:
            if entry["handle"] or len(entry["value"].split()) < COMPACT_TEXT_MIN_WORDS:
                return entry["handle"]
            text_id = f"t{session.next_text}"
            session.next_text += 1
            session.page.text[text_id] = entry["value"]
            entry["handle"] = text_id
            return text_id

        def value_handle(value: str) -> str:
            normalized = " ".join((value or "").split())
            existing = text_ids_by_value.get(normalized.casefold())
            if existing:
                return existing
            if len(normalized.split()) < COMPACT_TEXT_MIN_WORDS:
                return ""
            text_id = f"t{session.next_text}"
            session.next_text += 1
            session.page.text[text_id] = normalized
            text_ids_by_value[normalized.casefold()] = text_id
            return text_id

        def node_value(node: dict[str, Any]) -> str:
            return " ".join((
                node.get("contentText") or node.get("label") or node.get("text") or ""
            ).split())

        def atomic_value(value: str, handle: str = "") -> str:
            value = " ".join((value or "").split())
            if not value:
                return ""
            if len(value.split()) >= COMPACT_TEXT_MIN_WORDS:
                text_id = handle if handle.startswith("t") else value_handle(value)
                return f"{first_words(value)}… [{text_id};w:{len(value.split())}]" if text_id else first_words(value)
            return f"{value} [{handle}]" if handle else value

        def node_atom(node: dict[str, Any]) -> str:
            tag = node.get("sourceTag") or node.get("tag") or ""
            value = node_value(node)
            handle = (node.get("media_id") if tag == "img" else node.get("link_id")) or ""
            if not value:
                if tag == "table":
                    return "Quick facts"
                repeat = node.get("repeat")
                if repeat:
                    kind = "Repeated links" if repeat.get("kind") == "link_strip" else "Repeated items"
                    return f"{kind} [items:{repeat.get('items', 0)}]"
                heading = next((
                    child for child in node.get("children", [])
                    if re.fullmatch(r"h[1-6]", child.get("sourceTag") or child.get("tag") or "")
                    and node_value(child)
                ), None)
                if heading:
                    return node_atom(heading)
                return ""
            if not handle:
                handle = text_ids_by_value.get(value.casefold(), "")
            return atomic_value(value, handle)

        def sibling_context(node: dict[str, Any], parents: tuple[dict[str, Any], ...]) -> str:
            if not parents:
                return ""
            parent = parents[-1]
            siblings = parent.get("children", [])
            try:
                index = next(index for index, sibling in enumerate(siblings) if sibling is node)
            except StopIteration:
                return ""
            tag = node.get("sourceTag") or node.get("tag") or ""
            if tag == "dt":
                for sibling in siblings[index + 1:index + 3]:
                    if (sibling.get("sourceTag") or sibling.get("tag")) == "dd":
                        return node_atom(sibling)
            if tag == "dd":
                for sibling in reversed(siblings[max(0, index - 2):index]):
                    if (sibling.get("sourceTag") or sibling.get("tag")) == "dt":
                        return node_atom(sibling)
            if len(node_value(node).split()) <= 8:
                for sibling in siblings[index + 1:index + 3]:
                    sibling_tag = sibling.get("sourceTag") or sibling.get("tag") or ""
                    if sibling_tag in {"dd", "p", "blockquote"} and node_value(sibling):
                        return node_atom(sibling)
            return ""

        def associated_context(entry: dict[str, Any]) -> str:
            node = entry.get("node")
            parents = entry.get("parents") or ()
            if not node:
                return ""
            tag = node.get("sourceTag") or node.get("tag") or ""
            if tag in {"th", "td"}:
                row = next((
                    parent for parent in reversed(parents)
                    if (parent.get("sourceTag") or parent.get("tag")) == "tr"
                ), None)
                if row:
                    cells = [
                        child for child in row.get("children", [])
                        if (child.get("sourceTag") or child.get("tag")) in {"th", "td"} and node_value(child)
                    ]
                    rendered = [node_atom(cell) for cell in cells]
                    if len(rendered) > 1:
                        return f"{rendered[0]}: {' · '.join(rendered[1:])}"
            if tag == "dt":
                context = sibling_context(node, parents)
                if context:
                    return f"{node_atom(node)} — {context}"
            if tag == "dd":
                context = sibling_context(node, parents)
                if context:
                    return f"{context} — {node_atom(node)}"
            for index in range(len(parents) - 1, -1, -1):
                parent = parents[index]
                parent_tag = parent.get("sourceTag") or parent.get("tag") or ""
                if parent_tag in {"dt", "dd"}:
                    context = sibling_context(parent, parents[:index])
                    if context:
                        return (
                            f"{node_atom(parent)} — {context}"
                            if parent_tag == "dt" else f"{context} — {node_atom(parent)}"
                        )
            for parent in reversed(parents):
                parent_tag = parent.get("sourceTag") or parent.get("tag") or ""
                if parent_tag in {"p", "blockquote", "li", "dd", "article"} and node_value(parent):
                    return node_atom(parent)
            return sibling_context(node, parents)

        def parent_atoms(entry: dict[str, Any], context: str) -> list[str]:
            atoms: list[str] = []
            seen = {entry["value"].casefold(), context.casefold()}
            for parent in reversed(entry.get("parents") or ()):
                atom = node_atom(parent)
                key = atom.casefold()
                if not atom or key in seen:
                    continue
                seen.add(key)
                atoms.append(atom)
                if len(atoms) == 3:
                    break
            return atoms

        def score(entry: dict[str, Any]) -> tuple[int, int, int]:
            value = entry["value"].casefold()
            exact = int(value == needle)
            identifier = int(bool(re.fullmatch(r"[a-z0-9_.:-]+", query, re.I)) and needle in value)
            contextual = int(bool(entry.get("node")))
            return exact, identifier, contextual

        matches.sort(key=score, reverse=True)
        grouped: dict[str, tuple[dict[str, Any], str]] = {}
        for entry in matches:
            context = associated_context(entry)
            key = (context or entry["value"]).casefold()
            current = grouped.get(key)
            if current is None or len(entry["value"]) > len(current[0]["value"]):
                grouped[key] = (entry, context)
        results = list(grouped.values())
        lines = [f"## Search: {query}" + (f" [matches:{len(results)}]" if len(results) > 1 else ""), ""]
        for entry, context in results[:20]:
            value = entry["value"]
            handle = ensure_text_handle(entry)
            if len(results) == 1:
                excerpt, start, end, total = word_excerpt(value, max(0, match_start(value) - 12), 100)
                handle_suffix = (
                    f" [{handle};w:{start}-{max(start, end - 1)}/{total}]"
                    if handle.startswith("t") else (f" [{handle}]" if handle else "")
                )
                match_line = f"{excerpt}{handle_suffix}"
            else:
                excerpt, start, end, total = word_excerpt(value, max(0, match_start(value) - 5), 20)
                suffix = "…" if end < total else ""
                match_line = f"{excerpt}{suffix}{f' [{handle}]' if handle else ''}"
            lines.append(f"- {match_line}")
            if context and context.casefold() != match_line.casefold():
                lines.append(f"  - Context: {context}")
            for parent in parent_atoms(entry, context):
                lines.append(f"  - Parent: {parent}")
        if len(results) > 20:
            lines.append(f"- {len(results) - 20} more matches")
        return "\n".join(lines) + "\n"

    async def media_detail(self, session_id: str, page_id: str, media_id: str) -> str:
        session = await self.get(session_id, page_id)
        try:
            media = session.page.media[media_id]
        except KeyError as error:
            raise KeyError("UNKNOWN_ELEMENT_ID") from error
        lines = [f"[media:{media_id}]", "", f"**Type:** {media.get('type', 'media')}",
                 f"**Alt:** {media.get('alt') or '(none)'}", f"**Dimensions:** {media.get('width', 0)} × {media.get('height', 0)}"]
        if media.get("source"):
            lines.append(f"**Source:** {media['source']}")
        return "\n".join(lines) + "\n"

    @staticmethod
    def _hierarchy_lines(node: dict[str, Any], depth: int = 0) -> list[str]:
        tag = node.get("tag", "node")
        role = f" role:{node['role']}" if node.get("role") else ""
        label = node.get("label") or node.get("text") or ""
        text = node.get("text", "")
        if label and text and label.casefold() != text.casefold():
            label = f"{label}: {text}"
        state = node.get("state", "unknown")
        rect = node.get("rect") or [0, 0, 0, 0]
        line = f"{'  ' * depth}- `{tag}`{role} [{state}; x:{rect[0]}, y:{rect[1]}, w:{rect[2]}, h:{rect[3]}]"
        repeats = node.get("repeats") or ([node["repeat"]] if node.get("repeat") else [])
        for repeat_index, repeat in enumerate(repeats, start=1):
            core = ",".join(repeat.get("core", [])) or "content"
            optional = f"; optional:{','.join(repeat['optional'])}" if repeat.get("optional") else ""
            family = "" if repeat_index == 1 else f"-{repeat_index}"
            kind = f"; kind:{repeat['kind']}" if repeat.get("kind") else ""
            line += f" [repeating{family}:items:{repeat.get('items', 0)}; core:{core}{optional}{kind}]"
        if label:
            line += f" {label[:240]}"
        lines = [line]
        for child in node.get("children", []):
            lines.extend(V2SessionService._hierarchy_lines(child, depth + 1))
        return lines

    async def hierarchy(self, session_id: str, page_id: str, *, viewport_only: bool = False, max_nodes: int = 2000) -> str:
        session = await self.get(session_id, page_id)
        tree = await session.browser.dom_hierarchy(viewport_only=viewport_only, max_nodes=max_nodes)
        scope = "viewport" if viewport_only else "page"
        lines = [f"# {session.page.title} — {scope} hierarchy", "", f"[session:{session.id}] [page:{session.page.id}] [revision:{session.revision}]", ""]
        lines.extend(self._hierarchy_lines(tree))
        return "\n".join(lines) + "\n"

    async def axtree(
        self,
        session_id: str,
        page_id: str,
        *,
        max_nodes: int = 2000,
        include_ignored: bool = False,
    ) -> str:
        """Return Chromium's accessibility tree as a compact diagnostic map.

        AXTree roles and names enrich DOM geometry; they do not replace the
        geometry map because accessibility exposure is not equivalent to pixel
        visibility.
        """
        session = await self.get(session_id, page_id)
        tree = session.page.ax_tree
        if not tree or include_ignored:
            # Normal renders cache the exposed tree. Include-ignored remains a
            # diagnostic opt-in because it is intentionally not retained in
            # the compact page model.
            tree = await session.browser.accessibility_tree(
                max_nodes=max_nodes, include_ignored=include_ignored
            )
        nodes = {
            str(node.get("id")): node
            for node in tree.get("nodes", [])
            if node.get("id")
        }
        visited: set[str] = set()
        lines: list[str] = []

        def value_text(node: dict[str, Any]) -> str:
            for key in ("name", "value", "description"):
                value = " ".join(str(node.get(key) or "").split())
                if value:
                    return value
            return ""

        def walk(node_id: str, depth: int) -> None:
            if node_id in visited:
                return
            node = nodes.get(node_id)
            if not node:
                return
            visited.add(node_id)
            children = [
                str(child_id) for child_id in node.get("children", [])
                if str(child_id) in nodes
            ]
            if node.get("ignored") and not include_ignored:
                for child_id in children:
                    walk(child_id, depth)
                return
            role = " ".join(str(node.get("role") or "node").split())
            label = value_text(node)
            properties = node.get("properties") or {}
            states = []
            for key in ("expanded", "selected", "checked", "disabled", "focusable"):
                if key in properties and properties[key] not in (None, ""):
                    states.append(f"{key}:{str(properties[key]).lower()}")
            suffix = f" [{' '.join(states)}]" if states else ""
            line = f"{'  ' * depth}- {chr(96)}{role}{chr(96)}{suffix}"
            if label:
                line += f" {label[:240]}"
            lines.append(line)
            for child_id in children:
                walk(child_id, depth + 1)

        roots = [str(root) for root in tree.get("roots", [])]
        for root_id in roots:
            walk(root_id, 0)
        if not lines:
            lines.append("- (no exposed accessibility nodes)")
        scope = "including ignored" if include_ignored else "exposed"
        lines.insert(0, f"[AXTree: {scope}; nodes:{tree.get('count', 0)}; ignored:{tree.get('ignored_count', 0)}; semantic exposure, not geometry]")
        lines.insert(0, f"[session:{session.id}] [page:{session.page.id}] [revision:{session.revision}]")
        lines.insert(0, f"# {session.page.title} — accessibility tree")
        lines.insert(1, "")
        return "\n".join(lines) + "\n"

    async def axtree_search(
        self,
        session_id: str,
        page_id: str,
        query: str,
        *,
        role: str = "",
        limit: int = 20,
    ) -> str:
        """Search AXTree names and return compact semantic matches."""
        session = await self.get(session_id, page_id)
        query = " ".join((query or "").split())
        if not query or len(query) > 200:
            raise ValueError("AX search query must contain 1–200 characters")
        limit = max(1, min(int(limit), 50))
        requested_role = " ".join((role or "").split()).casefold()
        tree = session.page.ax_tree
        if not tree:
            tree = await session.browser.accessibility_tree(max_nodes=10_000)
        nodes = {
            str(node.get("id")): node
            for node in tree.get("nodes", [])
            if isinstance(node, dict) and node.get("id")
        }
        needle = query.casefold()

        def value_text(node: dict[str, Any]) -> str:
            for key in ("name", "value", "description"):
                value = " ".join(str(node.get(key) or "").split())
                if value:
                    return value
            return ""

        def state_text(node: dict[str, Any]) -> str:
            properties = node.get("properties") or {}
            states = []
            for key in ("expanded", "selected", "checked", "disabled", "focusable"):
                if key in properties and properties[key] not in (None, ""):
                    states.append(f"{key}:{str(properties[key]).lower()}")
            return f" [{', '.join(states)}]" if states else ""

        matches: list[dict[str, Any]] = []
        for node in nodes.values():
            if node.get("ignored"):
                continue
            node_role = " ".join(str(node.get("role") or "node").split())
            if requested_role and node_role.casefold() != requested_role:
                continue
            label = value_text(node)
            haystack = " ".join((node_role, label, str(node.get("value") or ""))).casefold()
            if needle not in haystack:
                continue
            ancestors: list[dict[str, str]] = []
            parent_id = str(node.get("parent_id") or "")
            visited: set[str] = set()
            while parent_id and parent_id not in visited and len(ancestors) < 3:
                visited.add(parent_id)
                parent = nodes.get(parent_id)
                if not parent:
                    break
                if not parent.get("ignored"):
                    ancestors.append({
                        "role": " ".join(str(parent.get("role") or "node").split()),
                        "label": value_text(parent),
                    })
                parent_id = str(parent.get("parent_id") or "")
            matches.append({"node": node, "role": node_role, "label": label, "ancestors": list(reversed(ancestors))})
            if len(matches) >= limit:
                break

        lines = [
            f"# {session.page.title} — accessibility search", "",
            f"[session:{session.id}] [page:{session.page.id}] [revision:{session.revision}]",
            f"[AXSearch: {query}; matches:{len(matches)}; semantic exposure, not geometry]", "",
        ]
        for match in matches:
            node = match["node"]
            label = f" {match['label']}" if match["label"] else ""
            lines.append(f"- `{match['role']}`{state_text(node)}{label} [ax:{node.get('id')}]")
            for parent in match["ancestors"]:
                parent_label = f" {parent['label']}" if parent["label"] else ""
                lines.append(f"  - parent `{parent['role']}`{parent_label}")
        if not matches:
            lines.append("- No accessibility matches.")
        return "\n".join(lines) + "\n"

    async def geometry(self, session_id: str, page_id: str, *, viewport_only: bool = False, max_nodes: int = 2000) -> str:
        """Return the experimental content-only visual map for a page."""
        session = await self.get(session_id, page_id)
        tree = await session.browser.content_geometry(viewport_only=viewport_only, max_nodes=max_nodes)
        scope = "viewport" if viewport_only else "page"
        lines = [f"# {session.page.title} — {scope} content geometry", "",
                 f"[session:{session.id}] [page:{session.page.id}] [revision:{session.revision}]",
                 "[coordinates:document pixels; controls/navigation/overlays omitted]", ""]
        lines.extend(self._hierarchy_lines(tree))
        return "\n".join(lines) + "\n"

    async def page_map(self, session_id: str, page_id: str, *, viewport_only: bool = False, max_nodes: int = 2000) -> str:
        """Return a compact diagnostic view of the V3 Petite Page Map."""
        session = await self.get(session_id, page_id)
        graph = session.page.page_graph
        newline = chr(10)
        if graph is None:
            return newline.join([
                f"# {session.page.title} — PPM",
                "",
                f"[session:{session.id}] [page:{session.page.id}] [revision:{session.revision}]",
                "",
                "PPM is unavailable for this session.",
                "",
            ])
        limit = max(100, min(max_nodes, 10000))
        nodes = [
            node for node in graph.nodes.values()
            if not viewport_only or node.visibility == "VISIBLE"
        ][:limit]
        if not nodes:
            return newline.join([
                f"# {session.page.title} — PPM",
                "",
                f"[session:{session.id}] [page:{session.page.id}] [revision:{session.revision}]",
                "",
                "PPM contains no nodes in the requested scope.",
                "",
            ])

        def bounds(node: Any) -> str:
            rect = node.bounds
            return f"x:{rect.x}, y:{rect.y}, w:{rect.width}, h:{rect.height}"

        def region_bounds(region_nodes: list[Any]) -> str:
            left = min(node.bounds.x for node in region_nodes)
            top = min(node.bounds.y for node in region_nodes)
            right = max(node.bounds.x + node.bounds.width for node in region_nodes)
            bottom = max(node.bounds.y + node.bounds.height for node in region_nodes)
            return f"x:{left}, y:{top}, w:{max(0, right - left)}, h:{max(0, bottom - top)}"

        region_nodes: dict[str, list[Any]] = {}
        for node in nodes:
            region_nodes.setdefault(node.region_id or "unknown", []).append(node)
        first_order = {
            region: min(node.reading_order for node in members)
            for region, members in region_nodes.items()
        }
        lines = [
            f"# {session.page.title} — PPM",
            "",
            f"[session:{session.id}] [page:{session.page.id}] [revision:{session.revision}]",
            f"[PPM: nodes:{len(nodes)}/{graph.count}; regions:{len(region_nodes)}; collections:{len(graph.collections)}; source:{','.join(graph.source)}]",
            "",
            "## Regions",
            "",
        ]
        for region, members in sorted(region_nodes.items(), key=lambda item: (first_order[item[0]], item[0])):
            visible = sum(node.visibility == "VISIBLE" for node in members)
            lines.append(f"- {region} [nodes:{len(members)}; visible:{visible}; {region_bounds(members)}]")
        lines.extend(("", "## Collections", ""))
        collections = list(graph.collections.values())
        if viewport_only:
            visible_ids = {node.id for node in nodes}
            collections = [collection for collection in collections if any(member_id in visible_ids for member_id in collection.member_ids)]
        collections.sort(key=lambda collection: min(
            (graph.nodes[member_id].reading_order for member_id in collection.member_ids if member_id in graph.nodes),
            default=10**9,
        ))
        if not collections:
            lines.append("- No detected collections.")
        else:
            for collection in collections:
                parent = graph.nodes.get(collection.parent_id)
                parent_region = parent.region_id if parent else "unknown"
                lines.append(
                    f"- {collection.id} [{collection.kind}; items:{len(collection.member_ids)}; "
                    f"confidence:{collection.confidence:.2f}; region:{parent_region}; "
                    f"parent:{collection.parent_id}; core:{','.join(collection.core) or 'content'}]"
                )
                shown = 20
                for member_id in collection.member_ids[:shown]:
                    node = graph.nodes.get(member_id)
                    if node is None:
                        continue
                    label = node.text[:160] if node.text else node.ax_name or node.tag
                    label = " ".join(label.split())
                    lines.append(f"  - {member_id} {node.tag} {label} [{node.visibility}; order:{node.reading_order}; {bounds(node)}]")
                if len(collection.member_ids) > shown:
                    lines.append(f"  - {len(collection.member_ids) - shown} more members [deferred]")
        lines.extend(("", "## Roots", ""))
        for root_id in graph.roots:
            node = graph.nodes.get(root_id)
            if node is not None:
                lines.append(f"- {root_id} {node.tag} {node.region_id or 'unknown'} [{bounds(node)}]")
        if graph.truncated:
            lines.extend(("", "[PPM truncated at configured node limit]"))
        return newline.join(lines).rstrip() + newline

    async def diagnostic_source(self, session_id: str, page_id: str, *, format: str = "md") -> tuple[str, str]:
        """Return an unsuppressed rendered-page artifact for extraction diagnostics."""
        session = await self.get(session_id, page_id)
        if format == "md":
            return await session.browser.diagnostic_markdown(), "text/markdown"
        if format == "html":
            return await session.browser.rendered_html(), "text/html"
        raise ValueError("format must be md or html")

    async def screenshot(self, session_id: str, page_id: str) -> bytes:
        """Capture the current browser viewport for visual benchmarking."""
        session = await self.get(session_id, page_id)
        return await session.browser.screenshot()

    async def patterns(self, session_id: str, page_id: str, *, viewport_only: bool = False, max_nodes: int = 2000) -> str:
        """Return approximate repeated subtree patterns discovered in geometry."""
        session = await self.get(session_id, page_id)
        tree = await session.browser.content_geometry(viewport_only=viewport_only, max_nodes=max_nodes)
        scope = "viewport" if viewport_only else "page"
        lines = [f"# {session.page.title} — {scope} repeated patterns", "",
                 f"[session:{session.id}] [page:{session.page.id}] [revision:{session.revision}]", ""]
        for index, pattern in enumerate(find_repeated_patterns(tree), start=1):
            x, y, width, height = pattern["rect"]
            optional = f"; optional:{','.join(pattern['optional'])}" if pattern["optional"] else ""
            lines.extend((f"## Pattern r{index} [items:{pattern['items']}; confidence:{pattern['confidence']}; container:{pattern['container']}; x:{x}, y:{y}, w:{width}, h:{height}]",
                          f"Core: {' → '.join(pattern['core'])}{optional}", "Samples:"))
            for sample in pattern["samples"]:
                preview = f" — {sample['preview']}" if sample["preview"] else ""
                lines.append(f"- child:{sample['index']} {' → '.join(sample['leaves'])}{preview}")
            lines.append("")
        if len(lines) == 4:
            lines.append("No strong repeated patterns found.")
        return "\n".join(lines).rstrip() + "\n"

    def _projection_markdown(
        self,
        session: V2Session,
        *,
        max_items: int = 12,
        tree_override: dict[str, Any] | None = None,
        reveal_offscreen: bool = False,
        viewport_band: bool = False,
        fragment_title: str = "",
        include_chrome: bool = True,
    ) -> str:
        """Project the stored rendered geometry into the canonical V2 Markdown."""
        tree = tree_override or session.page.geometry
        if not tree:
            return f"# {session.page.title}\n\nNo rendered page map is available.\n"
        # PPG metadata is attached only to the stored page geometry. Deferred
        # fragments have their own temporary tree and continue through the
        # existing projection path.
        page_graph = session.page.page_graph if tree is session.page.geometry else None
        text_handles: dict[str, str] = dict(session.page.text)
        by_text = {value: key for key, value in text_handles.items()}
        # The browser-side sibling bucket is deliberately cheap. Only run
        # the expensive Python subtree/LCS pass when it did not already find a
        # rich card repeat; this avoids paying several seconds on article and
        # product pages whose geometry already contains the needed buckets.
        def ppg_repeats(node: dict[str, Any]) -> list[dict[str, Any]]:
            """Translate one PPG collection into the renderer repeat shape."""
            if page_graph is None:
                return []
            member_indexes: dict[str, list[int]] = {}
            for index, child in enumerate(node.get("children", [])):
                collection_id = child.get("_v3_collection_id") or ""
                if collection_id:
                    member_indexes.setdefault(collection_id, []).append(index)
            repeats: list[dict[str, Any]] = []
            for collection_id, indexes in member_indexes.items():
                collection = page_graph.collections.get(collection_id)
                if collection is None or len(indexes) < 3:
                    continue
                core = list(collection.core) or ["text"]
                rich = {"image", "price", "heading", "long_text"} & set(core)
                repeats.append({
                    "items": len(indexes),
                    "indexes": indexes,
                    "core": core,
                    "optional": list(collection.optional),
                    "kind": "content" if rich else "link_strip",
                    "confidence": collection.confidence,
                    "_v3_collection_id": collection_id,
                })
            return repeats

        def has_rich_browser_repeat(node: dict[str, Any]) -> bool:
            candidates = node.get("repeats")
            if not isinstance(candidates, list):
                candidates = [node["repeat"]] if node.get("repeat") else []
            for candidate in candidates:
                core = set(candidate.get("core", []))
                if candidate.get("items", 0) >= 5 and "heading" in core and core & {"image", "price", "long_text"}:
                    return True
            return any(has_rich_browser_repeat(child) for child in node.get("children", []))

        def has_any_browser_repeat(node: dict[str, Any]) -> bool:
            """Whether this subtree already has browser-side repeat metadata."""
            if node.get("repeat") or node.get("repeats"):
                return True
            return any(has_any_browser_repeat(child) for child in node.get("children", []))

        fallback_repeats: dict[int, list[dict[str, Any]]] = {}
        if not has_rich_browser_repeat(tree):
            for pattern in find_repeated_patterns(tree):
                if pattern["items"] < 5 or pattern["confidence"] < 0.70:
                    continue
                if not {"heading", "long_text", "price"} & set(pattern["core"]):
                    continue
                parent_id = pattern["parent_id"]
                fallback_repeats.setdefault(parent_id, []).append(pattern)

        def compact(value: str) -> str:
            value = " ".join((value or "").split())
            if len(value.split()) < COMPACT_TEXT_MIN_WORDS:
                return value
            text_id = by_text.get(value)
            if text_id is None:
                text_id = f"t{session.next_text}"
                session.next_text += 1
                text_handles[text_id] = value
                by_text[value] = text_id
            return f"{first_words(value)}… [{text_id};w:{len(value.split())}]"

        def placeholder_text(value: str) -> bool:
            return bool(re.fullmatch(r"(?:loading|loading[.…]+|please wait)", " ".join(value.split()), re.IGNORECASE))

        def semantic_value(value: str) -> str:
            """Remove control prose while retaining the fact it describes."""
            value = " ".join((value or "").split())
            # Retail price widgets frequently split currency into separate
            # spans (symbol, whole, decimal, fraction). Normalize the spaces
            # here so the geometry projection never emits ``21 . 69``.
            value = value.replace("&pound;", "£").replace("&euro;", "€").replace("&#36;", "$")
            value = re.sub(r"([£$€])\s+(?=\d)", r"\1", value)
            value = re.sub(r"(?<=\d)\s*\.\s*(?=\d{2}(?:\D|$))", ".", value)
            if re.fullmatch(r"\d+\s*/\s*\d+", value):
                return ""
            navigation = re.fullmatch(r"select to navigate to\s+(.+)", value, re.I)
            if navigation:
                return navigation.group(1).strip()
            accessible_price = re.fullmatch(r"and now (?:it(?:'s| is) ).*?:\s*(.+)", value, re.I)
            if accessible_price and re.search(r"[$£€]\s?\d", accessible_price.group(1)):
                return accessible_price.group(1).strip()
            simple_price = re.fullmatch(r"and now (?:it(?:'s| is) )(?:between\s+)?(.+)", value, re.I)
            if simple_price and re.search(r"[$£€]\s?\d", simple_price.group(1)):
                return simple_price.group(1).strip()
            return value

        def rendered_value(node: dict[str, Any]) -> str:
            """Return what a person sees before an accessibility fallback.

            Geometry keeps ``label`` for the accessible name. On linked cards
            that name is often a generated value such as ``Go to
            /story-slug/`` while the actual headline lives in the element's
            direct ``text`` field. Treating the label as primary loses the
            headline and makes image-only card labels look like content.
            Atomic ``contentText`` remains the most faithful representation
            for paragraphs and table cells.
            """
            value = " ".join((
                node.get("contentText") or node.get("text") or node.get("label") or ""
            ).split())
            ax_name = " ".join((node.get("ax_name") or "").split())
            # Prefer an accessible semantic name only when the DOM value is
            # empty or a generated wrapper label. This recovers article/card
            # titles without replacing faithful rendered text.
            if ax_name and (not value or re.fullmatch(r"go to\s+(?:https?://|/)[^\s]+/?", value, re.I)):
                return ax_name
            return value

        def generated_link_label(node: dict[str, Any], value: str) -> bool:
            """Whether *value* is a browser-generated link description."""
            if not node.get("link_id") or node.get("text") or node.get("contentText"):
                return False
            return bool(re.fullmatch(
                r"go to\s+(?:https?://|/)[^\s]+/?", value.strip(), re.IGNORECASE
            ))

        def repeated_template_noise(value: str) -> bool:
            return bool(re.fullmatch(r"(?:from|item|product|slide)", value, re.I))

        def comparable(value: str) -> str:
            return re.sub(r"[^a-z0-9]+", "", value.casefold())

        def image_tokens(node: dict[str, Any], nearby: list[str] | None = None, *, include_links: bool = False) -> list[str]:
            tokens: list[str] = []
            seen_alt: set[str] = set()
            nearby_values = [comparable(value) for value in nearby or [] if value]

            def visit(current: dict[str, Any]) -> None:
                tag = current.get("sourceTag") or current.get("tag") or ""
                if tag == "img":
                    alt = " ".join((current.get("label") or "").split())
                    normalized = comparable(alt)
                    link_id = current.get("link_id")
                    if link_id and link_id in response_links:
                        linked_label = comparable(session.page.link_labels.get(link_id, ""))
                        if linked_label:
                            nearby_values.append(linked_label)
                    duplicate = bool(normalized and any(
                        normalized == value or (len(normalized) >= 12 and (normalized in value or value in normalized))
                        for value in nearby_values if value
                    ))
                    if _useful_image_alt(alt) and normalized not in seen_alt:
                        seen_alt.add(normalized)
                        media_handle = f" [{current['media_id']}]" if current.get("media_id") else ""
                        link = link_suffix(link_id) if include_links and link_id not in response_links else ""
                        if not duplicate:
                            preview = alt if len(alt.split()) <= 8 else f"{first_words(alt)}…"
                            tokens.append(f"{preview}{media_handle}{link}")
                    return
                for child in current.get("children", []):
                    visit(child)

            visit(node)
            return tokens

        local_values_cache: dict[int, list[str]] = {}

        def local_values(node: dict[str, Any]) -> list[str]:
            cache_key = id(node)
            if cache_key in local_values_cache:
                return local_values_cache[cache_key]
            values: list[str] = []
            def visit(current: dict[str, Any]) -> None:
                if (current.get("sourceTag") or current.get("tag")) == "img":
                    return
                value = semantic_value(rendered_value(current))
                if generated_link_label(current, value):
                    value = ""
                if (value and not placeholder_text(value)
                        and not re.fullmatch(r"(?:\[|\]|\[\d+(?:[\s,–-]\d+)*\]|\^)", value)
                        and value not in values):
                    values.append(value)
                if current.get("contentText"):
                    return
                for child in current.get("children", []):
                    visit(child)
            visit(node)

            # Join adjacent fragments from price widgets without flattening
            # unrelated text in the same container. Amazon commonly exposes
            # ``£``, ``21``, ``.``, ``69`` as four sibling spans.
            merged: list[str] = []
            index = 0
            while index < len(values):
                current = values[index]
                if current in {"£", "$", "€"} and index + 1 < len(values) and re.fullmatch(r"\d[\d,]*", values[index + 1]):
                    current += values[index + 1]
                    index += 1
                if (index + 2 < len(values)
                        and re.fullmatch(r"(?:[£$€])?\d[\d,]*", current)
                        and values[index + 1] == "."
                        and re.fullmatch(r"\d{2}", values[index + 2])):
                    current += f".{values[index + 2]}"
                    index += 2
                elif (index + 2 < len(values)
                      and re.fullmatch(r"\d[\d,]*", current)
                      and values[index + 1] == "."
                      and re.fullmatch(r"\d{2}", values[index + 2])):
                    current += f".{values[index + 2]}"
                    index += 2
                merged.append(current)
                index += 1
            local_values_cache[cache_key] = merged
            return merged

        def citation_fragment(value: str) -> bool:
            return bool(re.fullmatch(r"(?:\[|\]|\[\d+(?:[\s,–-]\d+)*\]|\^)", " ".join(value.split())))

        def repeats_disclosure_preview(value: str) -> bool:
            normalized = comparable(value)
            if len(normalized) < 12:
                return False
            for preview in disclosure_preview_values:
                if not preview:
                    continue
                if normalized == preview:
                    return True
                if normalized in preview or preview in normalized:
                    # A tiny accordion label such as “Width: 90cm” may be
                    # legitimately repeated in a longer visible paragraph.
                    # Suppress only substantial overlap, so the preview does
                    # not hide unrelated prose that happens to share a token.
                    shorter, longer = sorted((len(normalized), len(preview)))
                    if shorter / max(1, longer) >= 0.45:
                        return True
            return False

        def paragraph_value(node: dict[str, Any]) -> str:
            return " ".join((node.get("contentText") or " ".join(local_values(node))).split())

        def matching_descendant_link(node: dict[str, Any], value: str) -> str | None:
            target = comparable(value)
            if not target:
                return None
            found: str | None = None

            def visit(current: dict[str, Any]) -> None:
                nonlocal found
                if found:
                    return
                current_value = rendered_value(current)
                if current.get("link_id") and comparable(current_value) == target:
                    found = current["link_id"]
                    return
                for child in current.get("children", []):
                    visit(child)

            for child in node.get("children", []):
                visit(child)
            return found

        item_title_cache: dict[int, str] = {}

        def item_title(node: dict[str, Any]) -> str:
            cache_key = id(node)
            if cache_key in item_title_cache:
                return item_title_cache[cache_key]
            candidates: list[tuple[int, int, str]] = []

            def visit(current: dict[str, Any]) -> None:
                tag = current.get("sourceTag") or current.get("tag") or ""
                if tag == "img":
                    return
                value = semantic_value(rendered_value(current))
                if generated_link_label(current, value):
                    value = ""
                if (value and not repeated_template_noise(value) and not re.fullmatch(r"[$£€]\s?\d+(?:[.,]\d+)?(?:\s*[-–]\s*[$£€]?\d+(?:[.,]\d+)?)?", value)
                        and not placeholder_text(value)):
                    priority = 4 if re.fullmatch(r"h[1-6]", tag) else 3 if current.get("link_id") else 2 if tag == "img" else 1
                    # Prefer concise labels over an accessible name containing
                    # the entire card, while retaining enough words for a name.
                    candidates.append((priority, -abs(min(len(value.split()), 20) - 4), value))
                for child in current.get("children", []):
                    visit(child)

            visit(node)
            result = max(candidates, default=(0, 0, ""))[2]
            item_title_cache[cache_key] = result
            return result

        primary_link_cache: dict[int, str | None] = {}

        def primary_link_id(node: dict[str, Any]) -> str | None:
            cache_key = id(node)
            if cache_key in primary_link_cache:
                return primary_link_cache[cache_key]
            candidates: list[tuple[int, float, int, str]] = []
            card_title = item_title(node)

            def similarity(left: str, right: str) -> float:
                left = re.sub(r"[^a-z0-9]+", "", left.casefold())[:180]
                right = re.sub(r"[^a-z0-9]+", "", right.casefold())[:180]
                if not left or not right:
                    return 0.0
                if left in right or right in left:
                    return min(len(left), len(right)) / max(len(left), len(right))
                previous = list(range(len(right) + 1))
                for index, character in enumerate(left, start=1):
                    current = [index]
                    for other_index, other in enumerate(right, start=1):
                        current.append(min(current[-1] + 1, previous[other_index] + 1, previous[other_index - 1] + (character != other)))
                    previous = current
                return 1 - previous[-1] / max(len(left), len(right))

            def link_hint(link_id: str, value: str) -> str:
                href = session.page.links.get(link_id, "")
                path = unquote(urlparse(href).path).replace("-", " ").replace("_", " ")
                return " ".join((value, session.page.link_labels.get(link_id, ""), path))

            def visit(current: dict[str, Any], inside_heading: bool = False) -> None:
                link_id = current.get("link_id")
                value = " ".join((current.get("label") or current.get("text") or "").split())
                tag = current.get("sourceTag") or current.get("tag") or ""
                is_heading = inside_heading or bool(re.fullmatch(r"h[1-6]", tag))
                # Commerce cards commonly make the entire card an <a> whose
                # title is nested in spans. Keep that wrapper link even when
                # it has no direct text of its own.
                if link_id:
                    # A headline is the card's primary action. BBC-style
                    # cards also include category and attribution links, so a
                    # heading-associated link must outrank those by position.
                    # Search cards commonly contain a generic secondary
                    # action ("Show more", "Read more", etc.) which points
                    # back to the search page. It must never displace the
                    # card's real title link when choosing the item's handle.
                    generic_action = bool(re.fullmatch(
                        r"(?:show|read|view|see|learn|open|more)(?:\s+(?:more|all|details|results|story|article|options))?"
                        r"|(?:load|view)\s+more|next|previous|back|close",
                        value.casefold(),
                    ))
                    priority = 0 if generic_action else (2 if is_heading else 1)
                    candidates.append((priority, similarity(card_title, link_hint(link_id, value)), len(value) or 1, link_id))
                for child in current.get("children", []):
                    visit(child, is_heading)

            visit(node)
            result = max(candidates, default=(0, 0.0, 0, ""))[3] or None
            primary_link_cache[cache_key] = result
            return result

        def table_rows(node: dict[str, Any]) -> list[list[dict[str, Any]]]:
            rows: list[list[dict[str, Any]]] = []

            def visit(current: dict[str, Any]) -> None:
                tag = current.get("sourceTag") or current.get("tag")
                # Nested tables (for example Wikipedia's separate “Key”
                # table) are annotations, not rows of the parent table.
                if tag == "table" and current is not node:
                    return
                if tag == "tr":
                    cells = [child for child in current.get("children", []) if (child.get("sourceTag") or child.get("tag")) in {"th", "td"}]
                    if any(local_values(cell) for cell in cells):
                        rows.append(cells)
                    return
                for child in current.get("children", []):
                    visit(child)

            visit(node)
            return rows

        def table_notes(node: dict[str, Any]) -> list[str]:
            notes: list[str] = []

            def visit(current: dict[str, Any], nested: bool = False) -> None:
                tag = current.get("sourceTag") or current.get("tag")
                if tag == "table" and current is not node:
                    nested = True
                if nested and tag == "tr":
                    cells = [child for child in current.get("children", []) if (child.get("sourceTag") or child.get("tag")) in {"th", "td"}]
                    values = [table_cell_value(cell) for cell in cells if local_values(cell)]
                    if len(values) > 1 and values[0] in {"†", "‡", "*"}:
                        note = f"{values[0]} — {' · '.join(values[1:])}"
                        if note not in notes:
                            notes.append(note)
                    return
                for child in current.get("children", []):
                    visit(child, nested)

            visit(node)
            return notes

        # Controls are absent from content_geometry by design. Associate each
        # one with the smallest geometry container enclosing its centre so its
        # handle appears beside the content a human sees it with.
        control_owners: dict[int, list[tuple[str, dict[str, Any]]]] = {}

        def contains(rect: list[int] | tuple[int, ...], x: float, y: float) -> bool:
            if len(rect) < 4:
                return False
            left, top, width, height = rect[:4]
            return width > 0 and height > 0 and left <= x <= left + width and top <= y <= top + height

        def owner_for(control: dict[str, Any]) -> dict[str, Any]:
            rect = control.get("rect") or [0, 0, 0, 0]
            x, y, width, height = (list(rect) + [0, 0, 0, 0])[:4]
            centre_x, centre_y = x + width / 2, y + height / 2
            owner = tree
            owner_area = float("inf")

            def visit(node: dict[str, Any]) -> None:
                nonlocal owner, owner_area
                node_rect = node.get("rect") or [0, 0, 0, 0]
                if not contains(node_rect, centre_x, centre_y):
                    return
                children = node.get("children", [])
                area = node_rect[2] * node_rect[3] if len(node_rect) >= 4 else 0
                if children and area and area < owner_area:
                    owner, owner_area = node, area
                # A collapsed branch is projected as one deferred line. Do
                # not attach its control to a visible descendant, because the
                # parent will correctly suppress that descendant's output.
                if node.get("state") in {"collapsed", "below_viewport"}:
                    return
                for child in children:
                    visit(child)

            visit(tree)
            return owner

        if include_chrome:
            for control_id, control in session.page.controls.items():
                control_owners.setdefault(id(owner_for(control)), []).append((control_id, control))

        # A search filter sidebar is often visually inside <main>, rather than
        # an <aside>. Treat a dense cluster of disclosures in the left third
        # of the content map as interaction chrome. This is intentionally
        # conditional: prose pages and product accordions do not match it.
        root_rect = tree.get("rect") or [0, 0, 0, 0]
        root_left, _, root_width, _ = (list(root_rect) + [0, 0, 0, 0])[:4]
        left_limit = root_left + root_width * 0.34
        left_controls = [
            control for control in session.page.controls.values()
            if include_chrome
            and control.get("kind") == "disclosure"
            and (control.get("rect") or [0, 0, 0, 0])[0] + (control.get("rect") or [0, 0, 0, 0])[2] / 2 < left_limit
        ]
        sidebar_edge = None
        if len(left_controls) >= 3:
            candidate_edge = max((control.get("rect") or [0, 0, 0, 0])[0] + (control.get("rect") or [0, 0, 0, 0])[2] for control in left_controls)
            # A narrow article/help page can legitimately place all of its
            # content in the left column. Only suppress a dense control cluster
            # when the geometry also contains substantial primary content to
            # its right; otherwise disclosure handles for the page would vanish.
            right_content = False
            def inspect_right(current: dict[str, Any]) -> None:
                nonlocal right_content
                if right_content:
                    return
                rect = (list(current.get("rect") or []) + [0, 0, 0, 0])[:4]
                state = current.get("state", "visible")
                if (rect[0] >= candidate_edge + 80 and rect[2] >= 240 and rect[3] >= 40
                        and state not in {"hidden", "above_viewport"} and local_values(current)):
                    right_content = True
                    return
                for child in current.get("children", []):
                    inspect_right(child)
            inspect_right(tree)
            if right_content:
                sidebar_edge = candidate_edge

        heading_count_cache: dict[int, int] = {}

        def heading_count(node: dict[str, Any]) -> int:
            cache_key = id(node)
            if cache_key in heading_count_cache:
                return heading_count_cache[cache_key]
            tag = node.get("sourceTag") or node.get("tag") or ""
            result = int(bool(re.fullmatch(r"h[1-6]", tag))) + sum(heading_count(child) for child in node.get("children", []))
            heading_count_cache[cache_key] = result
            return result

        def direct_repeat_members(node: dict[str, Any], repeat: dict[str, Any]) -> list[dict[str, Any]]:
            children = node.get("children", [])
            indexes = repeat.get("indexes", list(range(len(children))))
            return [children[index] for index in indexes if 0 <= index < len(children)]

        nested_linked_items_cache: dict[tuple[int, int], list[dict[str, Any]]] = {}

        def nested_linked_items(node: dict[str, Any], depth: int = 0) -> list[dict[str, Any]]:
            if depth > 3:
                return []
            cache_key = (id(node), depth)
            if cache_key in nested_linked_items_cache:
                return nested_linked_items_cache[cache_key]
            source_tag = node.get("sourceTag") or node.get("tag")
            if source_tag in {"p", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd", "th", "td"}:
                return []
            raw_repeats = node.get("repeats")
            if not isinstance(raw_repeats, list):
                raw_repeats = [node["repeat"]] if node.get("repeat") else []
            choices: list[list[dict[str, Any]]] = []
            for repeat in raw_repeats:
                members = direct_repeat_members(node, repeat)
                links = [primary_link_id(member) for member in members]
                rich_members = sum(
                    bool({"image", "heading", "price"} & member_features(member))
                    for member in members
                )
                if (len(members) >= 3 and sum(bool(link) for link in links) / len(members) >= 0.75
                        and rich_members / len(members) >= 0.75
                        and len({link for link in links if link}) >= max(2, round(len(members) * 0.65))):
                    choices.append(members)

            children = node.get("children", [])
            direct_links = [primary_link_id(child) for child in children]
            rich_children = sum(
                bool({"image", "heading", "price"} & member_features(child))
                for child in children
            )
            if (len(children) >= 3
                    and sum(bool(link) for link in direct_links) / len(children) >= 0.75
                    and rich_children / len(children) >= 0.75
                    and len({link for link in direct_links if link}) >= max(2, round(len(children) * 0.65))):
                choices.append(children)
            for child in children:
                nested = nested_linked_items(child, depth + 1)
                if nested:
                    choices.append(nested)
            result = max(choices, key=len, default=[])
            nested_linked_items_cache[cache_key] = result
            return result

        member_features_cache: dict[int, set[str]] = {}

        def member_features(node: dict[str, Any]) -> set[str]:
            cache_key = id(node)
            if cache_key in member_features_cache:
                return member_features_cache[cache_key]
            features: set[str] = set()
            values = local_values(node)
            if values:
                features.add("text")
            if any(re.search(r"[$£€]\s?\d", value) for value in values):
                features.add("price")
            rect = (list(node.get("rect") or []) + [0, 0, 0, 0])[:4]
            if primary_link_id(node) and not node.get("children") and rect[2] >= 80 and rect[3] >= 80:
                # Image wrappers are often collapsed into a labelled anchor.
                # Its sizeable rendered box still distinguishes a visual card
                # from an inline prose or table-of-contents link.
                features.add("image")

            def visit(current: dict[str, Any]) -> None:
                tag = current.get("sourceTag") or current.get("tag") or ""
                if tag == "img":
                    features.add("image")
                if re.fullmatch(r"h[1-6]", tag):
                    features.add("heading")
                for child in current.get("children", []):
                    visit(child)

            visit(node)
            member_features_cache[cache_key] = features
            return features

        def promote_nested_items(repeat: dict[str, Any], members: list[dict[str, Any]]) -> dict[str, Any]:
            rows = [nested_linked_items(member) for member in members]
            populated = [row for row in rows if len(row) >= 3]
            if len(members) < 3 or len(populated) / len(members) < 0.75:
                return repeat
            flattened = [item for row in rows for item in row]
            links = [primary_link_id(item) for item in flattened]
            if (len(flattened) <= len(members)
                    or sum(bool(link) for link in links) / len(flattened) < 0.75
                    or len({link for link in links if link}) < round(len(flattened) * 0.65)):
                return repeat
            feature_counts: dict[str, int] = {}
            for item in flattened:
                for feature in member_features(item):
                    feature_counts[feature] = feature_counts.get(feature, 0) + 1
            core = [
                feature for feature in ("image", "heading", "text", "price")
                if feature_counts.get(feature, 0) / len(flattened) >= 0.75
            ]
            promoted = dict(repeat)
            promoted.update({
                "items": len(flattened),
                "core": core or ["text"],
                "kind": "content" if {"image", "heading", "price"} & set(core) else "link_strip",
                "_members": flattened,
                "_promoted_from_rows": len(populated),
            })
            return promoted

        def has_nested_repeat(node: dict[str, Any]) -> bool:
            """Whether a candidate member contains a more specific repeat.

            Carousel shells sometimes get bucketed together with their slide
            controls. If a member already contains a product/card repeat, the
            outer link strip is only a wrapper and must not consume that
            repeat or its sibling controls.
            """
            for child in node.get("children", []):
                if child.get("repeat") or child.get("repeats"):
                    return True
                if has_nested_repeat(child):
                    return True
            return False

        usable_repeats_cache: dict[int, list[dict[str, Any]]] = {}

        def usable_repeats(node: dict[str, Any]) -> list[dict[str, Any]]:
            cache_key = id(node)
            if cache_key in usable_repeats_cache:
                return usable_repeats_cache[cache_key]
            browser_repeats = node.get("repeats")
            if not isinstance(browser_repeats, list):
                browser_repeats = [node["repeat"]] if node.get("repeat") else []
            candidates = browser_repeats
            # PPG is a fallback for pages where browser-side repeat metadata
            # is absent. Do not let a wrapper-level PPG bucket flatten a
            # carousel/card repeat that already exists deeper in the subtree.
            if not candidates and not has_any_browser_repeat(node):
                candidates = ppg_repeats(node)
            if not candidates:
                candidates = fallback_repeats.get(id(node), [])
            accepted: list[dict[str, Any]] = []
            children = node.get("children", [])
            source_tag = node.get("sourceTag") or node.get("tag")
            for candidate in candidates:
                if not candidate or candidate.get("items", 0) < 3:
                    continue
                if (source_tag in {"p", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd", "th", "td"}
                        and candidate.get("kind") == "link_strip"):
                    # Inline anchors belong to their prose. Treating them as a
                    # collection discards the surrounding sentence and makes
                    # Wikipedia-style articles look like link directories.
                    continue
                indexes = candidate.get("indexes", list(range(len(children))))
                members = [children[index] for index in indexes if 0 <= index < len(children)]
                # Do not promote a wrapper's nested card repeats into one
                # flat list. Preserve the semantic section boundary instead.
                structural_members = [
                    member for member in members
                    if (member.get("sourceTag") or member.get("tag") or "")
                    in {"section", "article", "main", "group", "div", "ul", "ol"}
                ]
                nested_members = [member for member in structural_members if has_nested_repeat(member)]
                if (len(structural_members) >= 3
                        and len(nested_members) / len(structural_members) >= 0.75):
                    continue
                repeat = promote_nested_items(dict(candidate), members)
                semantic_members = repeat.get("_members", members)
                if (("indexes" in candidate and len(members) < 3)
                        or any(heading_count(member) >= 2 or len(local_values(member)) > 40 for member in semantic_members)):
                    continue
                core = set(repeat.get("core", []))
                linked_members = sum(bool(primary_link_id(member)) for member in semantic_members)
                link_strip = repeat.get("kind") == "link_strip" or (
                    len(semantic_members) >= 3
                    and linked_members / max(1, len(semantic_members)) >= 0.75
                    and not {"image", "price", "long_text"} & core
                )
                if link_strip and any(has_nested_repeat(member) for member in semantic_members):
                    # Keep the nested content repeat in place. Treating the
                    # carousel shell as a link strip merges every slide's
                    # descendants and can absorb a separate CTA such as
                    # “Value for every room”.
                    continue
                # A layout wrapper can itself be bucketed as a repeat when its
                # members are semantic sections (Spotify's home page is a
                # representative case). If most structural members contain a
                # more specific repeat, emit those nested sections instead of
                # flattening the whole page into one block.
                structural_members = [
                    member for member in semantic_members
                    if (member.get("sourceTag") or member.get("tag") or "")
                    in {"section", "article", "main", "group", "div", "ul", "ol"}
                ]
                nested_members = [member for member in structural_members if has_nested_repeat(member)]
                if (len(structural_members) >= 3
                        and len(nested_members) / len(structural_members) >= 0.75):
                    continue
                pattern_repeat = candidate in fallback_repeats.get(id(node), [])
                if not pattern_repeat and source_tag not in {"ul", "ol"} and not {"image", "price"} & core and not link_strip:
                    continue
                if link_strip:
                    repeat["kind"] = "link_strip"
                accepted.append(repeat)
            usable_repeats_cache[cache_key] = accepted
            return accepted

        def content_repeats(node: dict[str, Any]) -> list[dict[str, Any]]:
            """Keep strong heading/card repeats when strict bucketing rejects them."""
            accepted = usable_repeats(node)
            if accepted:
                return accepted
            raw = node.get("repeats")
            if not isinstance(raw, list):
                raw = [node["repeat"]] if node.get("repeat") else []
            fallback: list[dict[str, Any]] = []
            children = node.get("children", [])
            for candidate in raw:
                core = set(candidate.get("core", []))
                if (candidate.get("items", 0) < 3
                        or not {"heading", "image", "text"} & core
                        or candidate.get("kind") == "link_strip"):
                    continue
                indexes = candidate.get("indexes", list(range(len(children))))
                members = [children[index] for index in indexes if 0 <= index < len(children)]
                def has_image(member: dict[str, Any]) -> bool:
                    return ((member.get("sourceTag") or member.get("tag")) == "img"
                            or any(has_image(child) for child in member.get("children", [])))
                image_ratio = sum(has_image(member) for member in members) / max(1, len(members))
                if image_ratio >= 0.75 or "price" in core:
                    fallback.append(candidate)
            return fallback

        def repeat_key(repeat: dict[str, Any]) -> tuple[tuple[int, ...], str, int]:
            return (
                tuple(repeat.get("indexes", [])),
                str(repeat.get("kind", "")),
                int(repeat.get("items", 0)),
            )

        primary_repeat_node: dict[str, Any] | None = None
        primary_repeat_value_key: tuple[tuple[int, ...], str, int] | None = None
        primary_repeat_score = float("-inf")

        def select_primary_repeat(node: dict[str, Any]) -> None:
            nonlocal primary_repeat_node, primary_repeat_value_key, primary_repeat_score
            for repeat in content_repeats(node):
                core = set(repeat.get("core", []))
                rect = (list(node.get("rect") or []) + [0, 0, 0, 0])[:4]
                width_ratio = rect[2] / max(1, root_width)
                richness = 100 * int("price" in core) + 70 * int("heading" in core) + 30 * int("image" in core) + 15 * int("long_text" in core)
                count = min(100, repeat.get("items", 0))
                score = richness + min(20, count) * 2 + count * 0.1 + width_ratio * 20 - max(0, rect[1]) * 0.001
                if score > primary_repeat_score:
                    primary_repeat_node = node
                    primary_repeat_value_key = repeat_key(repeat)
                    primary_repeat_score = score
            for child in node.get("children", []):
                select_primary_repeat(child)

        select_primary_repeat(tree)

        lines = ([f"## {fragment_title}", ""] if fragment_title else [
            f"# {session.page.title}", "",
            "[legend: l link · t text · b expand · m media · n navigation · q site search · x deferred · scroll next viewport]",
            f"[session:{session.id}]", f"[page:{session.page.id}]", f"[revision:{session.revision}]", "",
        ])
        below_lines: list[tuple[int, str, str]] = []
        has_below_viewport = False
        emitted: set[tuple[int, int, int, int]] = set()
        response_links: set[str] = set()
        disclosure_preview_values: list[str] = []
        for control in session.page.controls.values():
            preview = control.get("preview") or ""
            disclosure_preview_values.extend(
                comparable(" ".join(paragraph.split()))
                for paragraph in re.split(r"\n\s*\n", preview)
                if " ".join(paragraph.split())
            )

        geometry_parents: dict[int, tuple[dict[str, Any], int]] = {}

        def index_parents(node: dict[str, Any]) -> None:
            for index, child in enumerate(node.get("children", [])):
                geometry_parents[id(child)] = (node, index)
                index_parents(child)

        index_parents(tree)

        def register_deferred(key: str, payload: dict[str, Any]) -> str:
            handle_id = session.page.deferred_keys.get(key)
            if handle_id is None:
                handle_id = f"x{session.next_expand}"
                session.next_expand += 1
                session.page.deferred_keys[key] = handle_id
            session.page.deferred[handle_id] = payload
            return handle_id

        def section_scope(node: dict[str, Any]) -> list[dict[str, Any]]:
            """Return a heading and its following sibling content as one section."""
            tag = node.get("sourceTag") or node.get("tag") or ""
            parent_record = geometry_parents.get(id(node))
            if not parent_record or not re.fullmatch(r"h[1-6]", tag):
                return [node]
            parent, index = parent_record
            level = int(tag[1])
            scope = [node]
            for sibling in parent.get("children", [])[index + 1:]:
                sibling_tag = sibling.get("sourceTag") or sibling.get("tag") or ""
                if re.fullmatch(r"h[1-6]", sibling_tag) and int(sibling_tag[1]) <= level:
                    break
                scope.append(sibling)
            return scope

        def link_suffix(link_id: str | None) -> str:
            if not link_id:
                return ""
            response_links.add(link_id)
            session.introduced_links.add(link_id)
            return f" [{link_id}]"

        def display_link(link_id: str, label: str) -> str:
            introduced = link_id in session.introduced_links
            suffix = link_suffix(link_id).strip()
            return suffix if introduced else f"{compact(label)} {suffix}"

        def table_cell_value(cell: dict[str, Any]) -> str:
            values = local_values(cell)
            value = compact(values[0]) if values else ""
            child_values: list[str] = []
            def collect_fragments(current: dict[str, Any]) -> None:
                children = current.get("children", [])
                if children:
                    for child in children:
                        collect_fragments(child)
                    return
                if (current.get("sourceTag") or current.get("tag")) == "img":
                    return
                candidates = local_values(current)
                if candidates and comparable(candidates[0]) not in {comparable(existing) for existing in child_values}:
                    child_values.append(candidates[0])

            for child in cell.get("children", []):
                collect_fragments(child)
            covered = sum(len(comparable(child_value)) for child_value in child_values)
            if (len(child_values) >= 2
                    and all(comparable(child_value) in comparable(value) for child_value in child_values)
                    and covered / max(1, len(comparable(value))) >= 0.8):
                # Flex/grid gaps are visual whitespace but innerText may join
                # adjacent inline children (Actorfilm producer). Child
                # boundaries provide a readable delimiter.
                source_order = comparable(value)
                child_values.sort(key=lambda child_value: source_order.find(comparable(child_value)))
                value = " · ".join(compact(child_value) for child_value in child_values)
            links: list[tuple[str, str, bool]] = []

            def visit(current: dict[str, Any]) -> None:
                link_id = current.get("link_id")
                if link_id and all(existing != link_id for existing, _, _ in links):
                    target = session.page.links.get(link_id, "")
                    if re.search(r"/wiki/(?:File|Image):|\.(?:avif|gif|jpe?g|png|svg|webp)(?:$|[?#])", target, re.I):
                        return
                    explicit = " ".join((current.get("label") or current.get("text") or "").split())
                    label = explicit or session.page.link_labels.get(link_id, "")
                    if label and _good_link_label(label) and not re.match(r"https?://", label, re.I):
                        links.append((link_id, label, bool(explicit)))
                for child in current.get("children", []):
                    visit(child)

            visit(cell)
            for link_id, label, explicit in sorted(links, key=lambda item: len(item[1]), reverse=True):
                suffix = link_suffix(link_id).strip()
                pattern = re.compile(re.escape(label), re.I)
                if pattern.search(value):
                    value = pattern.sub(lambda match: f" {match.group(0)} {suffix} ", value, count=1)
                    value = " ".join(value.split())
                elif explicit:
                    value = f"{value} · {label} {suffix}".strip(" ·")
            return re.sub(r"\s+([,.;:)])", r"\1", value)

        top_routes = session.page.navigation.get("top", []) if include_chrome else []
        route_link_ids = {item["link_id"] for item in top_routes}
        route_labels = {item["link_id"]: item["label"] for item in top_routes}
        if include_chrome and (top_routes or session.page.navigation.get("items") or session.page.searches):
            lines.extend(("## Navigation", ""))
        if top_routes:
            lines.append("Routes: " + " · ".join(display_link(item["link_id"], item["label"]) for item in top_routes))
        if session.page.navigation.get("items"):
            lines.append("More navigation [n1]")
        if top_routes or session.page.navigation.get("items"):
            lines.append("")
        if include_chrome and session.page.searches:
            lines.append("Search: " + " · ".join(
                f"{compact(search.get('label') or 'Site search')} [{search_id}]"
                for search_id, search in session.page.searches.items()
            ))
            lines.append("")
        # Keep the compact menu/routes at the top, but give the model an
        # explicit boundary before the visual page content begins.
        if include_chrome and (top_routes or session.page.navigation.get("items") or session.page.searches):
            lines.extend(("## Main content", ""))

        def contextual_route_links(node: dict[str, Any], primary: str | None) -> list[str]:
            found: list[str] = []

            def visit(current: dict[str, Any]) -> None:
                link_id = current.get("link_id")
                if link_id in route_link_ids and link_id != primary and link_id not in found:
                    found.append(link_id)
                for child in current.get("children", []):
                    visit(child)

            visit(node)
            return found[:2]

        def event_position(value: dict[str, Any]) -> tuple[int, int]:
            rect = value.get("rect") or [0, 0, 0, 0]
            return (rect[1] if len(rect) > 1 else 0, rect[0] if rect else 0)

        def emit_control(control_id: str, control: dict[str, Any], depth: int) -> None:
            lines.append(f"{'  ' * depth}- {compact(control['label'])} [{control_id}]")
            preview = control.get("preview") or ""
            if preview:
                for paragraph in re.split(r"\n\s*\n", preview):
                    paragraph = " ".join(paragraph.split())
                    if paragraph:
                        disclosure_preview_values.append(comparable(paragraph))
                        lines.append(f"{'  ' * (depth + 1)}- {compact(paragraph)}")

        def subtree_controls(node: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
            found: list[tuple[str, dict[str, Any]]] = []
            seen: set[str] = set()
            def visit(current: dict[str, Any]) -> None:
                for control_id, control in control_owners.get(id(current), []):
                    if control_id not in seen:
                        seen.add(control_id)
                        found.append((control_id, control))
                for child in current.get("children", []):
                    visit(child)
            visit(node)
            return found

        def dedupe_repeat_values(values: list[str]) -> list[str]:
            """Collapse accessible parent/child copies within one item."""
            result: list[tuple[str, str]] = []
            for raw_value in values:
                value = " ".join(raw_value.split())
                if not value:
                    continue
                # A card's accessible name is often repeated around its
                # visible child text: ``Name £9. Name £9`` or
                # ``Name £9. Name``. Preserve the richer fragment once.
                fragments = [fragment.strip() for fragment in re.split(r"(?:·|\.\s+)", value) if fragment.strip()]
                if len(fragments) >= 2:
                    normalized_fragments = [comparable(fragment) for fragment in fragments]
                    if all(
                        left == right or left in right or right in left
                        for index, left in enumerate(normalized_fragments)
                        for right in normalized_fragments[index + 1:]
                    ):
                        value = max(fragments, key=len)
                normalized = comparable(value)
                if not normalized:
                    continue
                replaced = False
                for index, (existing, existing_normalized) in enumerate(result):
                    if normalized == existing_normalized:
                        replaced = True
                        break
                    if normalized in existing_normalized:
                        replaced = True
                        break
                    if existing_normalized in normalized:
                        result[index] = (value, normalized)
                        replaced = True
                        break
                if not replaced:
                    result.append((value, normalized))
            return [value for value, _ in result]

        def emit_repeat(node: dict[str, Any], repeat: dict[str, Any], depth: int) -> None:
            kind = repeat.get("kind")
            core = ",".join(repeat.get("core", [])) or "text"
            children = node.get("children", [])
            member_indexes = repeat.get("indexes", list(range(len(children))))
            members = repeat.get("_members") or [
                children[index] for index in member_indexes if 0 <= index < len(children)
            ]

            def has_carousel_state(current: dict[str, Any]) -> bool:
                if current.get("state") == "carousel":
                    return True
                return any(has_carousel_state(child) for child in current.get("children", []))

            carousel = any(has_carousel_state(member) for member in members)
            if carousel:
                descriptor = "Carousel links [strip" if kind == "link_strip" else "Carousel items [block"
            else:
                descriptor = "Repeated links [strip" if kind == "link_strip" else "Repeated items [block"
            if viewport_band:
                members = [member for member in members if member.get("state", "visible") == "visible"]
                if not members:
                    return
            total_items = len(members) if viewport_band else int(repeat.get("items", len(members)))
            header_index = len(lines)
            lines.append(f"{'  ' * depth}- {descriptor}; items:{total_items}; fields:{core}]")
            def semantic_headings(node: dict[str, Any]) -> list[str]:
                values: list[str] = []
                def visit(current: dict[str, Any]) -> None:
                    tag = current.get("sourceTag") or current.get("tag") or ""
                    if current.get("ax_role") == "heading" or re.fullmatch(r"h[1-6]", tag):
                        value = " ".join((
                            current.get("ax_name") or current.get("contentText")
                            or current.get("text") or current.get("label") or ""
                        ).split())
                        if value and value not in values:
                            values.append(value)
                    for child in current.get("children", []):
                        visit(child)
                visit(node)
                return values

            member_values = [dedupe_repeat_values([*local_values(member), *semantic_headings(member)]) for member in members]
            common_values: set[str] = set.intersection(
                *({comparable(value) for value in values if value} for values in member_values)
            ) if member_values else set()
            shared = [
                value for value in member_values[0]
                if comparable(value) in common_values and not repeated_template_noise(value)
            ] if member_values else []
            if shared:
                lines.append(f"{'  ' * (depth + 1)}- Shared: {' · '.join(compact(value) for value in shared)}")
            first_row = len(lines)
            primary = node is primary_repeat_node and repeat_key(repeat) == primary_repeat_value_key
            limit = min(50, total_items) if kind == "link_strip" else max(100, max_items) if primary else max_items
            detailed_visible = 0
            emitted_items = 0
            for child in members[:limit]:
                detailed = kind == "link_strip" or not primary or (
                    child.get("state", "visible") == "visible" and detailed_visible < max_items
                )
                if detailed:
                    raw_values = [*local_values(child), *semantic_headings(child)]
                    values = [
                        compact(value) for value in raw_values
                        if comparable(value) not in common_values
                    ]
                    values = dedupe_repeat_values(values)
                    for control_id, control in subtree_controls(child):
                        control_label = compact(control["label"])
                        normalized_label = comparable(control["label"])
                        shown_values = [comparable(value) for value in values]
                        if any(normalized_label == value or normalized_label in value for value in shown_values):
                            values.append(f"[{control_id}]")
                        else:
                            values.append(f"{control_label} [{control_id}]")
                    detailed_visible += int(primary)
                else:
                    title = item_title(child)
                    values = [compact(title)] if title else []
                link = primary_link_id(child)
                if not values and link:
                    title = item_title(child)
                    values = [compact(title)] if title else []
                media_values = image_tokens(child, [*values, *shared])[:3] if detailed else []
                if values or media_values:
                    # A repeated content card needs its title at the card's
                    # position even when the same URL was introduced earlier
                    # (for example by an image/control). Link-strip repeats
                    # may still use the compact repeated-link form.
                    if link and link in session.introduced_links and "heading" not in set(repeat.get("core", [])):
                        known = comparable(session.page.link_labels.get(link, ""))
                        values = [value for value in values if comparable(value) != known] or values
                    suffix = link_suffix(link)
                    contextual_ids = contextual_route_links(child, link)
                    contextual_labels = {comparable(route_labels.get(link_id, "")) for link_id in contextual_ids}
                    values = [value for value in values if comparable(value) not in contextual_labels]
                    context_links = [
                        display_link(link_id, route_labels.get(link_id, link_id))
                        for link_id in contextual_ids
                    ]
                    lines.append(
                        f"{'  ' * (depth + 1)}- "
                        f"{' · '.join([*values, *media_values, *context_links])}{suffix}"
                    )
                    emitted_items += 1
            remaining = total_items - min(total_items, len(members[:limit]))
            if remaining and not viewport_band:
                rect = ",".join(str(value) for value in (node.get("rect") or []))
                key = f"items:{rect}:{repeat_key(repeat)}"
                handle_id = register_deferred(key, {
                    "kind": "items", "label": item_title(node) or "Repeated items",
                    "members": members, "shown": min(limit, len(members)), "core": list(repeat.get("core", [])),
                })
                lines.append(
                    f"{'  ' * (depth + 1)}- {remaining} more items "
                    f"[{handle_id};items:{len(members)}]"
                )
            if (self._collection_preview and not viewport_band and not fragment_title
                    and not remaining and total_items >= 2
                    and emitted_items == total_items == len(members)
                    and (not primary or detailed_visible == total_items)):
                title = "Carousel" if carousel else "Links" if kind == "link_strip" else "Items"
                rows = [line.lstrip() for line in lines[first_row:]]
                shared_lines = [line.lstrip() for line in lines[header_index + 1:first_row]]
                # Geometry counts only the detected group. An explicit wider
                # carousel/list count is stronger evidence that it is partial.
                declared_counts = {int(count) for row in rows
                                   for _, count in _COLLECTION_POSITION.findall(row)}
                if declared_counts and max(declared_counts) > total_items:
                    if len(declared_counts) == 1:
                        lines[header_index] = f"{'  ' * depth}- {title} ({total_items} of {max(declared_counts)} captured)"
                    return
                label = " ".join((node.get("ax_name") or node.get("label") or "").split())
                # Keep primary collections inline. For a bulky secondary
                # collection with its own label, retain the exact projected
                # rows behind resolve. An anonymous block stays discoverable inline.
                if (self._collection_preview_defer and not primary and label
                        and sum(map(len, rows)) >= COLLECTION_PREVIEW_DEFER_CHARS):
                    rect = ",".join(str(value) for value in (node.get("rect") or []))
                    handle_id = register_deferred(f"collection:{rect}:{repeat_key(repeat)}", {
                        "kind": "collection_rows", "label": label, "rows": rows,
                        "shared": shared_lines, "shown": 0,
                    })
                    lines[header_index:] = [
                        f"{'  ' * depth}- {label} [{handle_id};items:{total_items}]"
                    ]
                else:
                    count_label = f"all {total_items}" if declared_counts == {total_items} else str(total_items)
                    lines[header_index] = f"{'  ' * depth}- {title} ({count_label} captured)"

        def merge_price_children(children: list[dict[str, Any]]) -> list[dict[str, Any]]:
            """Join adjacent currency/decimal spans from retail price widgets."""
            merged: list[dict[str, Any]] = []
            index = 0
            while index < len(children):
                run: list[dict[str, Any]] = []
                values: list[str] = []
                cursor = index
                while cursor < len(children):
                    child = children[cursor]
                    child_values = local_values(child)
                    if len(child_values) != 1 or child.get("children"):
                        break
                    candidate = child_values[0]
                    if not (candidate in {"£", "$", "€"}
                            or re.fullmatch(r"\d[\d,]*", candidate)
                            or candidate == "."
                            or re.fullmatch(r"\d{2}", candidate)):
                        break
                    run.append(child)
                    values.append(candidate)
                    cursor += 1
                    if len(values) >= 3 and values[-2] == "." and re.fullmatch(r"\d{2}", values[-1]):
                        break
                if len(values) >= 3 and values[-2] == "." and re.fullmatch(r"\d{2}", values[-1]):
                    start = 0
                    if values[0] in {"£", "$", "€"}:
                        start = 1
                    if start < len(values) - 2 and re.fullmatch(r"\d[\d,]*", values[start]):
                        text = "".join(values)
                        rects = [(list(item.get("rect") or []) + [0, 0, 0, 0])[:4] for item in run]
                        left = min(rect[0] for rect in rects)
                        top = min(rect[1] for rect in rects)
                        right = max(rect[0] + rect[2] for rect in rects)
                        bottom = max(rect[1] + rect[3] for rect in rects)
                        merged.append({
                            "tag": "span", "sourceTag": "span", "label": "", "text": text,
                            "contentText": text, "state": run[0].get("state", "visible"),
                            "rect": [left, top, right - left, bottom - top],
                            "link_id": run[0].get("link_id"), "href": run[0].get("href", ""),
                            "children": [],
                        })
                        index = cursor
                        continue
                merged.append(children[index])
                index += 1
            return merged

        def emit_children(node: dict[str, Any], depth: int) -> None:
            repeats = content_repeats(node)
            repeat_for_child: dict[int, dict[str, Any]] = {}
            children = list(node.get("children", []))
            if not repeats:
                children = merge_price_children(children)
            for repeat in repeats:
                indexes = repeat.get("indexes", list(range(len(children))))
                for child_index in indexes:
                    if 0 <= child_index < len(children):
                        repeat_for_child.setdefault(id(children[child_index]), repeat)
            emitted_repeats: set[tuple[tuple[int, ...], str, int]] = set()
            events: list[tuple[tuple[int, int], int, int, Any]] = []
            for index, child in enumerate(children):
                events.append((event_position(child), 0, index, child))
            for index, (control_id, control) in enumerate(control_owners.get(id(node), [])):
                events.append((event_position(control), 1, index, (control_id, control)))
            ordered = sorted(events)
            index = 0
            while index < len(ordered):
                _, kind, _, value = ordered[index]
                source_tag = (value.get("sourceTag") or value.get("tag")) if not kind else ""
                repeat = repeat_for_child.get(id(value)) if not kind else None
                if repeat:
                    key = repeat_key(repeat)
                    if key not in emitted_repeats:
                        emit_repeat(node, repeat, depth)
                        emitted_repeats.add(key)
                    index += 1
                    continue
                if not kind and source_tag == "p" and value.get("state", "visible") == "visible":
                    merged: list[str] = []
                    start_index = index
                    while index < len(ordered):
                        _, next_kind, _, next_value = ordered[index]
                        next_tag = (next_value.get("sourceTag") or next_value.get("tag")) if not next_kind else ""
                        if (next_kind or next_tag != "p"
                                or next_value.get("state", "visible") != "visible"
                                or id(next_value) in repeat_for_child):
                            break
                        text = paragraph_value(next_value)
                        # Accordion contents are temporarily present in the DOM
                        # while their original geometry remains in the page map.
                        # Do not emit that duplicate paragraph copy; the compact
                        # preview under its bN control is the canonical location.
                        if text and repeats_disclosure_preview(text) and not matching_descendant_link(next_value, text):
                            index += 1
                            continue
                        if text and (not merged or len(" ".join(merged + [text]).split()) <= 150):
                            merged.append(text)
                            index += 1
                            continue
                        break
                    if index > start_index:
                        if merged:
                            lines.append(f"{'  ' * depth}- {compact(' '.join(merged))}")
                        continue
                if kind:
                    control_id, control = value
                    emit_control(control_id, control, depth + int(bool(repeats)))
                else:
                    emit(value, depth)
                index += 1

        def emit(node: dict[str, Any], depth: int = 0) -> None:
            nonlocal has_below_viewport
            state = node.get("state", "visible")
            if viewport_band and state == "above_viewport":
                return
            if reveal_offscreen and state in {"above_viewport", "below_viewport"}:
                state = "visible"
            if state == "hidden":
                # A disclosure can be located in content that itself is below
                # the initial viewport. Keep the handle discoverable even when
                # the map compacts that branch.
                for control_id, control in control_owners.get(id(node), []):
                    emit_control(control_id, control, depth + 1)
                return
            rect = tuple(node.get("rect", [0, 0, 0, 0]))
            if sidebar_edge is not None and node is not tree and len(rect) >= 4 and rect[0] + rect[2] <= sidebar_edge:
                return
            if state == "below_viewport" and node is not primary_repeat_node:
                # A compact repeated content block is usually a hero/card
                # region, not boilerplate. Keep its titles available even
                # when the block starts below the first viewport; otherwise a
                # whole visible-on-scroll card row collapses to one opaque xN.
                below_repeats = [
                    repeat for repeat in content_repeats(node)
                    if repeat.get("items", 0) >= 3
                    and {"heading", "image", "text"} & set(repeat.get("core", []))
                ]
                if below_repeats and not viewport_band:
                    has_below_viewport = True
                    for repeat in below_repeats:
                        emit_repeat(node, repeat, depth)
                    for control_id, control in control_owners.get(id(node), []):
                        below_lines.append((depth + 1, f"{compact(control['label'])} [{control_id}]", ""))
                    return
                has_below_viewport = True
                if rect not in emitted and local_values(node):
                    emitted.add(rect)
                    tag = node.get("sourceTag") or node.get("tag") or ""
                    if re.fullmatch(r"h[1-6]", tag) or tag in {"section", "article"} or heading_count(node):
                        raw_label = item_title(node)
                        label = compact(raw_label)
                        if label:
                            scope = section_scope(node)
                            key = f"section:{','.join(str(value) for value in rect)}:{raw_label}"
                            handle_id = register_deferred(key, {"kind": "section", "label": raw_label, "nodes": scope})
                            below_lines.append((depth, label, handle_id))
                for control_id, control in control_owners.get(id(node), []):
                    below_lines.append((depth + 1, f"{compact(control['label'])} [{control_id}]", ""))
                return
            if state == "collapsed":
                for control_id, control in control_owners.get(id(node), []):
                    emit_control(control_id, control, depth + 1)
                return
            source_tag = node.get("sourceTag") or node.get("tag")
            # A visible accordion often leaves its original definition-list or
            # key/value geometry in the page map as well.  Compare the complete
            # atomic group (label + value), not just the short dt label, and
            # keep the bN preview as its canonical location.
            if (source_tag in {"group", "dt", "dd"}
                    and node.get("children")
                    and not control_owners.get(id(node))):
                grouped_value = " ".join(local_values(node)).strip()
                if (grouped_value
                        and repeats_disclosure_preview(grouped_value)
                        and not matching_descendant_link(node, grouped_value)):
                    return
            if source_tag in {"dt", "dd"} and not control_owners.get(id(node)):
                parent_info = geometry_parents.get(id(node))
                parent = parent_info[0] if parent_info else None
                grouped_value = " ".join(local_values(parent)).strip() if parent else ""
                grouped_normalized = comparable(grouped_value)
                if (grouped_normalized
                        and any(grouped_normalized in preview for preview in disclosure_preview_values)
                        and not matching_descendant_link(parent, grouped_value)):
                    return
            # Repeat metadata describes this node's own children. Project
            # those families in place while retaining any unmatched siblings,
            # rather than allowing generic wrapper logic to flatten them.
            if content_repeats(node):
                value = semantic_value(rendered_value(node))
                if generated_link_label(node, value):
                    value = ""
                if value:
                    lines.append(f"{'  ' * depth}- {compact(value)}")
                    depth += 1
                emit_children(node, depth)
                return
            value = semantic_value(rendered_value(node))
            ax_heading = " ".join((node.get("ax_name") or "").split()) if node.get("ax_role") == "heading" else ""
            if ax_heading and comparable(ax_heading) != comparable(value):
                lines.append(f"{'  ' * depth}- {compact(ax_heading)}")
            if generated_link_label(node, value):
                value = ""
            if citation_fragment(value) or re.fullmatch(r"[.,:;|·›]+", value):
                value = ""
            tag = source_tag
            if tag == "img":
                for image_value in image_tokens(node, include_links=True):
                    lines.append(f"{'  ' * depth}- {image_value}")
                return
            if tag == "table":
                rows = table_rows(node)
                if rows:
                    def has_headers(current: dict[str, Any]) -> bool:
                        return ((current.get("sourceTag") or current.get("tag")) == "th"
                                or any(has_headers(child) for child in current.get("children", [])))

                    quick_facts = has_headers(node)
                    rendered_rows_with_indexes = [
                        (index, [table_cell_value(cell) for cell in row if local_values(cell)])
                        for index, row in enumerate(rows)
                    ]
                    rendered_rows_with_indexes = [
                        (index, row) for index, row in rendered_rows_with_indexes if row
                    ]

                    # A real column header is represented by a row made only
                    # of <th> cells. It describes the following records; it is
                    # not itself a fact/data item. Row-label tables (for
                    # example Wikipedia infoboxes) use <th> + <td>, so they
                    # remain ordinary rows.
                    header_candidates = [
                        (index, row) for index, row in enumerate(rows)
                        if len(row) >= 2 and all(
                            (cell.get("sourceTag") or cell.get("tag")) == "th" for cell in row
                        )
                    ]
                    header_index = max(
                        header_candidates,
                        key=lambda candidate: (len(candidate[1]), -candidate[0]),
                        default=(None, None),
                    )[0]
                    header_values: list[str] = []
                    if header_index is not None:
                        for index, row in rendered_rows_with_indexes:
                            if index == header_index:
                                header_values = row
                                break
                    rendered_rows = [
                        row for index, row in rendered_rows_with_indexes if index != header_index
                    ]
                    table_label = "Quick facts" if quick_facts else "Table"
                    if header_values:
                        columns = ",".join(value for value in header_values if value)
                        table_label += f" [columns:{columns}]" if columns else ""
                    lines.append(f"{'  ' * depth}- {table_label}")
                    for note in table_notes(node):
                        lines.append(f"{'  ' * (depth + 1)}- Note: {note}")
                    for row in rendered_rows[:12]:
                        if len(row) > 1:
                            lines.append(f"{'  ' * (depth + 1)}- {row[0]}: {' · '.join(row[1:])}")
                        else:
                            lines.append(f"{'  ' * (depth + 1)}- {row[0]}")
                    if len(rendered_rows) > 12:
                        rect_key = ",".join(str(value) for value in (node.get("rect") or []))
                        handle_id = register_deferred(f"table:{rect_key}", {
                            "kind": "table_rows", "label": "Quick facts" if quick_facts else "Table",
                            "rows": rendered_rows, "shown": 12,
                        })
                        lines.append(
                            f"{'  ' * (depth + 1)}- {len(rendered_rows) - 12} more rows "
                            f"[{handle_id};items:{len(rendered_rows)}]"
                        )
                    table_values = [value for row in rendered_rows for value in row]
                    for image_value in image_tokens(node, table_values, include_links=True)[:6]:
                        lines.append(f"{'  ' * (depth + 1)}- {image_value}")
                return
            # A link can contain nested spans/groups (for example “8 C.F.R.
            # §§” wrapping “1003.2(g)(4)”). Treat the complete rendered link
            # as one atomic item so its label and handle are not lost when the
            # wrapper itself is non-semantic.
            if tag == "a" and node.get("children"):
                direct_anchor = semantic_value(rendered_value(node))
                if generated_link_label(node, direct_anchor):
                    direct_anchor = ""
                anchor_values = dedupe_repeat_values([direct_anchor, *local_values(node)])
                anchor_value = " ".join(anchor_values)
                if anchor_value:
                    link = node.get("link_id") or matching_descendant_link(node, anchor_value)
                    introduced = bool(link and link in session.introduced_links)
                    known = comparable(session.page.link_labels.get(link, "")) if link else ""
                    shown = "" if introduced and comparable(anchor_value) == known else compact(anchor_value)
                    suffix = link_suffix(link)
                    if shown:
                        lines.append(f"{'  ' * depth}- {shown}{suffix}".rstrip())
                        return
                    if not node.get("children"):
                        if suffix:
                            lines.append(f"{'  ' * depth}- {suffix}".rstrip())
                        return
                # Some news cards wrap the heading/summary in an anchor whose
                # accessible name is already known (or generated elsewhere).
                # Do not let that wrapper's bare handle swallow descendants.
                emit_children(node, depth)
                return
            structural = tag in {"main", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "p", "blockquote", "li"}
            heading_child = next((child for child in node.get("children", []) if (child.get("sourceTag") or child.get("tag", "")).startswith("h") and local_values(child)), None)
            if not structural and not value and heading_child is not None:
                heading = compact(local_values(heading_child)[0])
                lines.append(f"{'  ' * depth}- {heading}")
                for child in node.get("children", []):
                    if child is not heading_child:
                        emit(child, depth + 1)
                for control_id, control in control_owners.get(id(node), []):
                    emit_control(control_id, control, depth + 1)
                return
            if structural and not value and tag.startswith("h"):
                values = local_values(node)
                value = values[0] if values else ""
            if tag == "h1" and value.casefold() in session.page.title.casefold():
                value = ""
            if value and (structural or not node.get("children")):
                descendant_link = matching_descendant_link(node, value)
                link = node.get("link_id") or descendant_link
                if repeats_disclosure_preview(value) and not link:
                    value = ""
                introduced = bool(link and link in session.introduced_links)
                suffix = link_suffix(link)
                known = comparable(session.page.link_labels.get(link, "")) if link else ""
                shown = "" if introduced and comparable(value) == known else compact(value)
                if shown or suffix:
                    lines.append(f"{'  ' * depth}- {shown}{suffix}".rstrip())
                    depth += 1 if node.get("children") and structural else 0
                # A paragraph's inline anchors are part of its prose, not
                # separate child content. Their targets remain addressable if
                # the paragraph itself is linked, while its full text is
                # available from the text handle.
                if tag == "p":
                    return
                child_values = [child_value for child in node.get("children", []) for child_value in local_values(child)]
                if descendant_link and not any(comparable(child_value) != comparable(value) for child_value in child_values):
                    return
            emit_children(node, depth)

        emit(tree)

        # A dynamic search result can retain its anchor in the geometry map
        # while the repeat projector emits only the heading text. Reattach
        # handles for linked headings at their rendered line, keeping results
        # followable without exposing every auxiliary link.
        heading_links: list[tuple[str, str]] = []

        def collect_heading_links(node: dict[str, Any], in_heading: bool = False) -> None:
            tag = node.get("sourceTag") or node.get("tag") or ""
            heading = in_heading or bool(re.fullmatch(r"h[1-6]", tag))
            link_id = node.get("link_id")
            if heading and link_id:
                label = session.page.link_labels.get(link_id, "") or " ".join((node.get("label") or node.get("text") or "").split())
                if label and (link_id, label) not in heading_links:
                    heading_links.append((link_id, label))
            for child in node.get("children", []):
                collect_heading_links(child, heading)

        collect_heading_links(tree)
        for link_id, label in heading_links:
            if link_id in response_links or len(label.split()) < 2:
                continue
            target = comparable(label)
            if len(target) < 8:
                continue
            for line_index, line in enumerate(lines):
                if not line.lstrip().startswith("-") or f"[{link_id}]" in line:
                    continue
                candidate = re.sub(r"\[[^\]]+\]", " ", line.lstrip(" -"))
                candidate = comparable(candidate)
                if candidate == target or (len(target) >= 16 and target in candidate):
                    lines[line_index] = line.rstrip() + f" [{link_id}]"
                    response_links.add(link_id)
                    session.introduced_links.add(link_id)
                    break

        if has_below_viewport and not fragment_title:
            lines.extend(("", "## Below viewport [BV]", ""))
            if below_lines:
                minimum_depth = min(depth for depth, _, _ in below_lines)
                seen_below: set[str] = set()
                for depth, label, handle_id in below_lines:
                    key = comparable(label)
                    if not key or key in seen_below:
                        continue
                    seen_below.add(key)
                    suffix = f" [{handle_id}]" if handle_id else ""
                    lines.append(f"{'  ' * max(0, depth - minimum_depth)}- {label}{suffix}")
            lines.append("- Continue [scroll]")
        session.page.text = text_handles
        return _factor_repeated_phrases("\n".join(lines).rstrip() + "\n", media=session.page.media,
                                        phrases=session.phrases)

    async def projection(self, session_id: str, page_id: str, *, max_items: int = 12) -> str:
        """Return the canonical geometry-backed V2 Markdown projection."""
        session = await self.get(session_id, page_id)
        return self._projection_markdown(session, max_items=max_items)

    async def navigation(self, session_id: str, page_id: str, navigation_id: str) -> str:
        """Expand the compact rendered navigation tree."""
        session = await self.get(session_id, page_id)
        navigation = session.page.navigation
        if navigation_id != navigation.get("id"):
            raise KeyError("UNKNOWN_ELEMENT_ID")
        items = navigation.get("items", [])
        lines = [f"## Navigation [{navigation_id}]", ""]
        if not items:
            return "\n".join([*lines, "No navigation routes found."]) + "\n"
        minimum_depth = min(item.get("depth", 0) for item in items)
        for item in items:
            depth = max(0, min(5, item.get("depth", 0) - minimum_depth))
            lines.append(f"{'  ' * depth}- {item['label']} [{item['link_id']}]")
            session.introduced_links.add(item["link_id"])
        return "\n".join(lines) + "\n"

    async def expand_control(self, session_id: str, page_id: str, control_id: str) -> tuple[V2Session, str]:
        session = await self.get(session_id, page_id)
        try:
            control = session.page.controls[control_id]
        except KeyError as error:
            raise KeyError("UNKNOWN_ELEMENT_ID") from error
        if control.get("kind") != "disclosure":
            raise ValueError("UNAVAILABLE_ACTION")
        if self._preserve_overlays:
            if hasattr(session.browser, "reject_optional_cookies"):
                await session.browser.reject_optional_cookies()
        else:
            await session.browser.dismiss_transient_overlays()
        text = await session.browser.disclosure_text(control["selector"])
        if text:
            return session, f"## {control['label']} [{control_id}]\n\n{text}\n"
        return session, f"## {control['label']} [{control_id}]\n\n[unavailable: isolated disclosure content not found]\n"

    async def form_detail(self, session_id: str, page_id: str, form_id: str) -> str:
        session = await self.get(session_id, page_id)
        try:
            form = session.page.forms[form_id]
        except KeyError as error:
            raise KeyError("UNKNOWN_ELEMENT_ID") from error
        lines = [f"## {form['label']} [form:{form_id}; method:{form['method']}]", ""]
        for field in form["fields"]:
            options = f"; options:{','.join(option['label'] for option in field['options'])}" if field.get("options") else ""
            lines.append(f"- {field['label']} [input:{field['id']}; type:{field['type']}{'; required' if field['required'] else ''}{options}]")
        return "\n".join(lines) + "\n"

    async def patch_form(self, session_id: str, page_id: str, form_id: str, values: dict[str, Any]) -> str:
        session = await self.get(session_id, page_id)
        try:
            form = session.page.forms[form_id]
        except KeyError as error:
            raise KeyError("UNKNOWN_ELEMENT_ID") from error
        await session.browser.set_form_values(form["fields"], values)
        form["values"].update(values)
        return await self.form_detail(session_id, page_id, form_id)

    async def submit_form(self, session_id: str, page_id: str, form_id: str, action_id: str, *, confirm: bool = False) -> tuple[V2Session, str]:
        session = await self.get(session_id, page_id)
        try:
            form = session.page.forms[form_id]
            action = next(action for action in form["actions"] if action["id"] == action_id)
        except (KeyError, StopIteration) as error:
            raise KeyError("UNKNOWN_ELEMENT_ID") from error
        if form["method"] != "GET" and not confirm:
            raise V2ConfirmationRequiredError("CONFIRMATION_REQUIRED")
        await session.browser.submit_form(action["selector"])
        session.revision += 1
        session.page = await self._render(session, session.page.url)
        if hasattr(session.browser, "reset_viewport"):
            await session.browser.reset_viewport()
        return session, self._markdown(session)

    async def delete(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session is not None:
            await session.browser.close()

    async def close_all(self) -> None:
        for session_id in list(self._sessions):
            await self.delete(session_id)
