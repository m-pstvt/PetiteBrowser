"""Internal V3 Petite Page Graph built from browser evidence.

The graph deliberately keeps evidence relationships separate from the public
V2 Markdown projection. It accepts the existing geometry/AX dictionaries so
Milestone 1 does not require another browser round trip.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable


MAX_GRAPH_NODES = 10_000
_MIN_GRAPH_NODES = 100


@dataclass(frozen=True)
class GraphBounds:
    """Document-space rectangle captured by the browser."""

    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0

    @classmethod
    def from_rect(cls, rect: Any) -> "GraphBounds":
        values = list(rect or []) if isinstance(rect, (list, tuple)) else []
        values = (values + [0, 0, 0, 0])[:4]
        try:
            x, y, width, height = (int(round(float(value))) for value in values)
        except (TypeError, ValueError):
            x, y, width, height = 0, 0, 0, 0
        return cls(x, y, max(0, width), max(0, height))

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass
class PPGNode:
    """One internal graph node with independent evidence relationships."""

    id: str
    tag: str
    source_tag: str
    label: str = ""
    rendered_text: str = ""
    raw_text: str = ""
    content_text: str = ""
    bounds: GraphBounds = field(default_factory=GraphBounds)
    visibility: str = "UNKNOWN"
    visibility_confidence: float = 0.0
    role: str = ""
    ax_name: str = ""
    ax_ignored: bool = False
    href: str = ""
    media_source: str = ""
    clickable: bool = False
    focusable: bool = False
    editable: bool = False
    component_classes: tuple[str, ...] = ()
    component_data: tuple[str, ...] = ()
    component_layout: str = ""
    dom_parent_id: str | None = None
    layout_parent_id: str | None = None
    ax_parent_id: str | None = None
    region_id: str | None = None
    collection_id: str | None = None
    reading_order: int = 0
    children: list[str] = field(default_factory=list)
    evidence: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        return self.rendered_text or self.raw_text or self.label

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe diagnostic representation."""
        return {
            "id": self.id,
            "tag": self.tag,
            "source_tag": self.source_tag,
            "label": self.label,
            "text": {
                "rendered": self.rendered_text,
                "raw": self.raw_text,
                "content": self.content_text,
            },
            "bounds": self.bounds.to_dict(),
            "visibility": {
                "state": self.visibility,
                "confidence": self.visibility_confidence,
            },
            "accessibility": {
                "role": self.role,
                "name": self.ax_name,
                "ignored": self.ax_ignored,
                "parent_id": self.ax_parent_id,
            },
            "interaction": {
                "href": self.href,
                "clickable": self.clickable,
                "focusable": self.focusable,
                "editable": self.editable,
            },
            "component": {
                "classes": list(self.component_classes),
                "data": list(self.component_data),
                "layout": self.component_layout,
            },
            "relations": {
                "dom_parent": self.dom_parent_id,
                "layout_parent": self.layout_parent_id,
                "region": self.region_id,
                "collection": self.collection_id,
                "reading_order": self.reading_order,
                "children": list(self.children),
            },
            "evidence": list(self.evidence),
        }


@dataclass
class PPGCollection:
    """A layout-peer collection candidate."""

    id: str
    parent_id: str
    member_ids: list[str]
    kind: str = "collection"
    confidence: float = 0.0
    signals: tuple[str, ...] = ()
    core: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "parent_id": self.parent_id,
            "members": list(self.member_ids),
            "kind": self.kind,
            "confidence": self.confidence,
            "signals": list(self.signals),
            "core": list(self.core),
            "optional": list(self.optional),
        }


@dataclass
class PageGraph:
    """Bounded PPG snapshot for one page epoch."""

    nodes: dict[str, PPGNode] = field(default_factory=dict)
    roots: list[str] = field(default_factory=list)
    collections: dict[str, PPGCollection] = field(default_factory=dict)
    truncated: bool = False
    source: tuple[str, ...] = ("dom", "layout")

    @property
    def count(self) -> int:
        return len(self.nodes)

    def visible_nodes(self) -> list[PPGNode]:
        return [node for node in self.nodes.values() if node.visibility == "VISIBLE"]

    def get(self, node_id: str) -> PPGNode | None:
        return self.nodes.get(node_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "count": self.count,
            "roots": list(self.roots),
            "collections": [collection.to_dict() for collection in self.collections.values()],
            "truncated": self.truncated,
            "source": list(self.source),
            "nodes": [node.to_dict() for node in self.nodes.values()],
        }


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _visibility_state(raw: Any) -> tuple[str, float]:
    state = _clean(raw).casefold()
    if state == "visible":
        return "VISIBLE", 1.0
    if state in {"above_viewport", "below_viewport", "offscreen"}:
        return "OFFSCREEN", 0.95
    if state in {"hidden", "css_hidden"}:
        return "CSS_HIDDEN", 0.9
    if state in {"collapsed", "inactive", "carousel"}:
        return "INACTIVE", 0.8
    if state in {"deferred", "rendering_deferred"}:
        return "RENDERING_DEFERRED", 0.7
    if state in {"clipped", "occluded", "detached"}:
        return state.upper(), 0.7
    return "UNKNOWN", 0.0


def _component_values(raw: Any, key: str) -> tuple[str, ...]:
    if not isinstance(raw, dict):
        return ()
    values = raw.get(key) or ()
    if not isinstance(values, (list, tuple)):
        return ()
    return tuple(_clean(value) for value in values if _clean(value))


def _ax_index(ax_tree: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(ax_tree, dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for raw in ax_tree.get("nodes", ()) or ():
        if not isinstance(raw, dict):
            continue
        backend_id = raw.get("backend_dom_node_id")
        if backend_id is None:
            continue
        result[str(backend_id)] = raw
    return result


def _iter_children(node: dict[str, Any]) -> Iterable[dict[str, Any]]:
    for child in node.get("children", ()) or ():
        if isinstance(child, dict):
            yield child


def _region_for(node: PPGNode) -> str | None:
    role = node.role.casefold()
    tag = node.source_tag.casefold()
    if tag == "nav" or role in {"navigation", "menubar"}:
        return "navigation"
    if tag == "header" or role == "banner":
        return "header"
    if tag == "main" or role == "main":
        return "main"
    if tag == "aside" or role in {"complementary", "region"}:
        return "sidebar"
    if tag == "footer" or role == "contentinfo":
        return "footer"
    if tag == "dialog" or role in {"dialog", "alertdialog"}:
        return "dialog"
    return None


def _node_features(node: PPGNode, graph: PageGraph) -> set[str]:
    features: set[str] = set()
    if node.href or node.clickable:
        features.add("link")
    if node.media_source or node.source_tag == "img":
        features.add("image")
    value = node.text
    if value:
        features.add("long_text" if len(value.split()) > 20 else "text")
        if any(symbol in value for symbol in ("£", "$", "€")):
            features.add("price")
    if node.source_tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        features.add("heading")
    for child_id in node.children:
        child = graph.nodes.get(child_id)
        if child is not None:
            features.update(_node_features(child, graph))
    return features


def _ratio(left: int, right: int) -> float:
    if left <= 0 or right <= 0:
        return 0.0
    return min(left, right) / max(left, right)


def _peer_similarity(left: PPGNode, right: PPGNode, left_features: set[str], right_features: set[str]) -> float:
    feature_union = left_features | right_features
    feature_score = len(left_features & right_features) / len(feature_union) if feature_union else 0.0
    size_score = (_ratio(left.bounds.width, right.bounds.width) + _ratio(left.bounds.height, right.bounds.height)) / 2
    same_tag = float(left.source_tag == right.source_tag)
    same_role = float(bool(left.role and left.role == right.role))
    layout_peer = float(bool(left.component_layout and left.component_layout == right.component_layout))
    x_gap = abs(left.bounds.x - right.bounds.x)
    y_gap = abs(left.bounds.y - right.bounds.y)
    slot_score = float(
        x_gap <= max(left.bounds.width, right.bounds.width) * 2
        or y_gap <= max(left.bounds.height, right.bounds.height) * 2
    )
    return (
        0.35 * feature_score
        + 0.25 * size_score
        + 0.15 * same_tag
        + 0.10 * same_role
        + 0.10 * layout_peer
        + 0.05 * slot_score
    )


def _annotate_regions_and_order(graph: PageGraph) -> None:
    """Assign advisory regions and stable sibling reading order."""
    def visit_region(node_id: str, inherited: str = "main") -> None:
        node = graph.nodes[node_id]
        node.region_id = _region_for(node) or inherited
        node.children.sort(
            key=lambda child_id: (
                graph.nodes[child_id].bounds.y,
                graph.nodes[child_id].bounds.x,
                graph.nodes[child_id].bounds.width,
            )
        )
        for child_id in node.children:
            visit_region(child_id, node.region_id or inherited)

    for root_id in graph.roots:
        visit_region(root_id)

    order = 0

    def visit_order(node_id: str) -> None:
        nonlocal order
        node = graph.nodes[node_id]
        node.reading_order = order
        order += 1
        for child_id in node.children:
            visit_order(child_id)

    for root_id in graph.roots:
        visit_order(root_id)


def _detect_collections(graph: PageGraph) -> None:
    """Find local layout-peer buckets without requiring equal subtrees."""
    next_collection = 1
    for parent in graph.nodes.values():
        candidates = [
            graph.nodes[child_id]
            for child_id in parent.children
            if child_id in graph.nodes
            and graph.nodes[child_id].visibility not in {"CSS_HIDDEN", "DETACHED"}
            and graph.nodes[child_id].bounds.width > 8
            and graph.nodes[child_id].bounds.height > 8
        ]
        if len(candidates) < 3:
            continue
        profiles = {node.id: _node_features(node, graph) for node in candidates}
        buckets: list[list[PPGNode]] = []
        for candidate in candidates:
            best: list[PPGNode] | None = None
            best_score = 0.0
            for bucket in buckets:
                prototype = bucket[0]
                score = _peer_similarity(candidate, prototype, profiles[candidate.id], profiles[prototype.id])
                if score >= 0.58 and score > best_score:
                    best, best_score = bucket, score
            if best is None:
                buckets.append([candidate])
            else:
                best.append(candidate)

        for bucket in buckets:
            if len(bucket) < 3:
                continue
            scores = [
                _peer_similarity(
                    member,
                    bucket[0],
                    profiles[member.id],
                    profiles[bucket[0].id],
                )
                for member in bucket[1:]
            ]
            confidence = sum(scores) / len(scores) if scores else 1.0
            if confidence < 0.58:
                continue
            member_ids = [member.id for member in bucket]
            feature_counts: dict[str, int] = {}
            for member in bucket:
                for feature in profiles[member.id]:
                    feature_counts[feature] = feature_counts.get(feature, 0) + 1
            core = tuple(sorted(
                feature for feature, count in feature_counts.items()
                if count / len(bucket) >= 0.75
            ))
            optional = tuple(sorted(
                feature for feature, count in feature_counts.items()
                if count >= 2 and count / len(bucket) < 0.75
            ))
            layout_values = {member.component_layout for member in bucket if member.component_layout}
            x_values = {member.bounds.x for member in bucket}
            y_values = {member.bounds.y for member in bucket}
            if len(x_values) > len(y_values) and len(x_values) > 1:
                kind = "horizontal_collection"
            elif len(y_values) > 1:
                kind = "vertical_collection"
            else:
                kind = "collection"
            signals = ["shared_parent", "slot_geometry", "feature_similarity"]
            if layout_values:
                signals.append("layout_peer")
            collection_id = f"c{next_collection}"
            next_collection += 1
            collection = PPGCollection(
                collection_id,
                parent.id,
                member_ids,
                kind,
                round(confidence, 3),
                tuple(signals),
                core,
                optional,
            )
            graph.collections[collection_id] = collection
            for member in bucket:
                if member.collection_id is None:
                    member.collection_id = collection_id


def annotate_geometry(geometry: dict[str, Any] | None, graph: PageGraph) -> dict[str, Any] | None:
    """Attach internal PPG references to the source geometry tree."""
    if not isinstance(geometry, dict):
        return geometry

    def visit(raw: dict[str, Any]) -> None:
        node_id = raw.get("_v3_id")
        node = graph.nodes.get(str(node_id)) if node_id else None
        if node is not None:
            raw["_v3_region"] = node.region_id or ""
            raw["_v3_collection_id"] = node.collection_id or ""
            raw["_v3_reading_order"] = node.reading_order
        for child in _iter_children(raw):
            visit(child)

    visit(geometry)
    return geometry


def _finalize_graph(graph: PageGraph) -> PageGraph:
    _annotate_regions_and_order(graph)
    _detect_collections(graph)
    return graph


def build_page_graph(
    geometry: dict[str, Any] | None,
    ax_tree: dict[str, Any] | None = None,
    *,
    max_nodes: int = 5_000,
) -> PageGraph:
    """Build a bounded PPG from existing geometry and AX evidence.

    Geometry nodes currently do not carry backend DOM IDs, so AX annotations
    added by the V2 enrichment pass (ax_role/ax_name) are used directly.
    This keeps the builder useful for real browsers and lightweight test doubles.
    """
    limit = max(_MIN_GRAPH_NODES, min(int(max_nodes), MAX_GRAPH_NODES))
    graph = PageGraph(source=("dom", "layout", "accessibility") if isinstance(ax_tree, dict) and ax_tree.get("supported") else ("dom", "layout"))
    if not isinstance(geometry, dict):
        return graph

    ax_by_backend = _ax_index(ax_tree)
    sequence = 0

    def visit(raw: dict[str, Any], parent_id: str | None) -> str | None:
        nonlocal sequence
        if sequence >= limit:
            graph.truncated = True
            return None
        sequence += 1
        node_id = f"v{sequence}"

        source_tag = _clean(raw.get("sourceTag") or raw.get("tag") or "group").casefold()
        tag = _clean(raw.get("tag") or source_tag).casefold() or "group"
        label = _clean(raw.get("label"))
        raw_text = _clean(raw.get("text"))
        content_text = _clean(raw.get("contentText"))
        rendered_text = content_text or raw_text or label
        bounds = GraphBounds.from_rect(raw.get("rect"))
        visibility, confidence = _visibility_state(raw.get("state"))

        component = raw.get("component") if isinstance(raw.get("component"), dict) else {}
        ax_role = _clean(raw.get("ax_role") or component.get("role"))
        ax_name = _clean(raw.get("ax_name"))
        ax_ignored = bool(raw.get("ax_ignored", False))
        backend_id = raw.get("backendDOMNodeId")
        if backend_id is not None:
            ax = ax_by_backend.get(str(backend_id))
            if ax:
                ax_role = ax_role or _clean(ax.get("role"))
                ax_name = ax_name or _clean(ax.get("name"))
                ax_ignored = bool(ax.get("ignored", False))

        href = _clean(raw.get("href"))
        media_source = _clean(raw.get("mediaSource") or raw.get("media_source"))
        evidence = ["dom", "layout"]
        if ax_role or ax_name or ax_ignored:
            evidence.append("accessibility")
        if href or media_source:
            evidence.append("interaction" if href else "media")

        # Keep an opaque cross-reference on the source geometry. It is
        # internal metadata used by the projection adapter and never emitted
        # as an agent-facing handle.
        raw["_v3_id"] = node_id
        node = PPGNode(
            id=node_id,
            tag=tag,
            source_tag=source_tag,
            label=label,
            rendered_text=rendered_text,
            raw_text=raw_text,
            content_text=content_text,
            bounds=bounds,
            visibility=visibility,
            visibility_confidence=confidence,
            role=ax_role,
            ax_name=ax_name,
            ax_ignored=ax_ignored,
            href=href,
            media_source=media_source,
            clickable=bool(href),
            component_classes=_component_values(component, "classes"),
            component_data=_component_values(component, "data"),
            component_layout=_clean(component.get("layout")),
            dom_parent_id=parent_id,
            layout_parent_id=parent_id,
            evidence=tuple(evidence),
        )
        graph.nodes[node_id] = node
        if parent_id is None:
            graph.roots.append(node_id)
        else:
            parent = graph.nodes.get(parent_id)
            if parent is not None:
                parent.children.append(node_id)

        for child in _iter_children(raw):
            child_id = visit(child, node_id)
            if child_id is None and sequence >= limit:
                break
        return node_id

    visit(geometry, None)
    return _finalize_graph(graph)
