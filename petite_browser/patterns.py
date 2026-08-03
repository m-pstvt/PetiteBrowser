"""Approximate repeated-subtree discovery for the rendered content map."""

from __future__ import annotations

from collections import Counter
from typing import Any


def _token(node: dict[str, Any]) -> str | None:
    value = f"{node.get('label', '')} {node.get('text', '')}".strip()
    tag = node.get("sourceTag") or node.get("tag", "")
    if tag == "img" or node.get("tag") == "img":
        return "image"
    if not value:
        return None
    if any(word in value.casefold() for word in ("sale", "sold out", "clearance", "new")):
        return "badge"
    if "colour" in value.casefold() or "color" in value.casefold():
        return "variants"
    if any(symbol in value for symbol in ("£", "$", "€")) or "login to see price" in value.casefold():
        return "price"
    if str(tag).startswith("h") and len(str(tag)) == 2 and str(tag)[1].isdigit():
        return "heading"
    return "long_text" if len(value.split()) > 20 else "text"


def _leaves(node: dict[str, Any]) -> list[str]:
    tokens: list[str] = []

    def walk(current: dict[str, Any]) -> None:
        token = _token(current)
        if token:
            tokens.append(token)
        for child in current.get("children", []):
            walk(child)

    walk(node)
    return tokens


def _preview(node: dict[str, Any]) -> str:
    values: list[str] = []

    def walk(current: dict[str, Any]) -> None:
        value = (current.get("label") or current.get("text") or "").strip()
        if value and len(values) < 2:
            values.append(" ".join(value.split()[:8]))
        for child in current.get("children", []):
            walk(child)

    walk(node)
    return " · ".join(values)


def _lcs(left: list[str], right: list[str]) -> list[str]:
    """Small ordered alignment for card-sized leaf sequences."""
    table = [[[] for _ in range(len(right) + 1)] for _ in range(len(left) + 1)]
    for left_index, left_value in enumerate(left, start=1):
        for right_index, right_value in enumerate(right, start=1):
            if left_value == right_value:
                table[left_index][right_index] = table[left_index - 1][right_index - 1] + [left_value]
            else:
                table[left_index][right_index] = max(table[left_index - 1][right_index], table[left_index][right_index - 1], key=len)
    return table[-1][-1]


def _shape_similarity(left: dict[str, Any], right: dict[str, Any]) -> float:
    _, _, left_width, left_height = left.get("rect", [0, 0, 1, 1])
    _, _, right_width, right_height = right.get("rect", [0, 0, 1, 1])
    if not min(left_width, left_height, right_width, right_height):
        return 0.0
    return (min(left_width, right_width) / max(left_width, right_width) + min(left_height, right_height) / max(left_height, right_height)) / 2


def _similarity(candidate: dict[str, Any], prototype: dict[str, Any]) -> float:
    shared = len(_lcs(candidate["leaves"], prototype["leaves"]))
    length_ratio = min(len(candidate["leaves"]), len(prototype["leaves"])) / max(len(candidate["leaves"]), len(prototype["leaves"]))
    # A two-leaf header may be wholly contained in a product card sequence,
    # but it is not another product card. Require comparable local richness.
    if length_ratio < 0.40:
        return 0.0
    alignment = shared / max(len(candidate["leaves"]), len(prototype["leaves"]))
    union = set(candidate["leaves"]) | set(prototype["leaves"])
    jaccard = len(set(candidate["leaves"]) & set(prototype["leaves"])) / len(union) if union else 0.0
    same_tag = float(candidate["tag"] == prototype["tag"])
    return 0.55 * alignment + 0.15 * jaccard + 0.15 * same_tag + 0.15 * _shape_similarity(candidate["node"], prototype["node"])


def find_repeated_patterns(tree: dict[str, Any]) -> list[dict[str, Any]]:
    """Find local, approximately repeated child subtrees in a geometry tree."""
    patterns: list[dict[str, Any]] = []

    def inspect(parent: dict[str, Any], depth: int) -> None:
        children = parent.get("children", [])
        candidates = []
        for index, child in enumerate(children):
            leaves = _leaves(child)
            if len(leaves) < 2:
                continue
            candidates.append({"node": child, "index": index, "leaves": leaves, "tag": child.get("sourceTag") or child.get("tag", "group")})
        buckets: list[list[dict[str, Any]]] = []
        for candidate in candidates:
            best: list[dict[str, Any]] | None = None
            best_score = 0.0
            for bucket in buckets:
                prototype = bucket[0] if len(bucket) == 1 else {"node": bucket[0]["node"], "tag": bucket[0]["tag"], "leaves": _consensus([member["leaves"] for member in bucket])}
                score = _similarity(candidate, prototype)
                if score >= 0.70 and score > best_score:
                    best, best_score = bucket, score
            if best is None:
                buckets.append([candidate])
            else:
                best.append(candidate)
        for bucket in buckets:
            if len(bucket) < 3:
                continue
            core = _consensus([member["leaves"] for member in bucket])
            # A shared sequence of only generic text is too weak to call a
            # component pattern; it commonly describes arbitrary wrappers.
            if len(core) < 2 or (set(core) == {"text"} and len(core) < 3):
                continue
            counts = Counter(token for member in bucket for token in set(member["leaves"]))
            list_items = (parent.get("sourceTag") or parent.get("tag")) in {"ul", "ol"} and all(member["tag"] == "li" for member in bucket)
            if not list_items and not {"image", "price", "heading", "long_text"} & set(counts):
                continue
            optional = sorted(token for token, count in counts.items() if token not in core)
            confidence = sum(_similarity(member, {"node": bucket[0]["node"], "tag": bucket[0]["tag"], "leaves": core}) for member in bucket) / len(bucket)
            patterns.append({
                "container": parent.get("sourceTag") or parent.get("tag", "group"),
                "parent_id": id(parent),
                "rect": parent.get("rect", [0, 0, 0, 0]),
                "depth": depth,
                "items": len(bucket),
                "indexes": [member["index"] for member in bucket],
                "core": core,
                "optional": optional,
                "confidence": round(confidence, 2),
                "samples": [{"index": member["index"] + 1, "leaves": member["leaves"], "preview": _preview(member["node"])} for member in bucket[:3]],
            })
        for child in children:
            inspect(child, depth + 1)

    inspect(tree, 0)
    return sorted(patterns, key=lambda pattern: (pattern["depth"], -pattern["items"]))


def _consensus(sequences: list[list[str]]) -> list[str]:
    result = sequences[0] if sequences else []
    for sequence in sequences[1:]:
        result = _lcs(result, sequence)
    return result
