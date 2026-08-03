"""Compact Markdown page model for the v2 browser API.

The v2 serializer is deliberately Markdown-first.  It keeps repeated DOM
patterns together and uses short bracketed handles for deferred data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class RepeatingBlock:
    id: str
    label: str
    count: int
    fields: list[str]
    items: list[dict[str, Any]] = field(default_factory=list)
    expand: str | None = None
    deferred_index: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class ControlGroup:
    id: str
    label: str
    options: list[str]
    kind: str = "options"


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def first_words(text: str, count: int = 5) -> str:
    words = _clean(text).split()
    return " ".join(words[:count])


def word_excerpt(text: str, start: int = 0, count: int = 100) -> tuple[str, int, int, int]:
    words = _clean(text).split()
    start = max(0, min(start, len(words)))
    end = min(len(words), start + max(0, count))
    return " ".join(words[start:end]), start, end, len(words)


def _handle(kind: str, identifier: str, **values: object) -> str:
    suffix = "; ".join(f"{key}:{value}" for key, value in values.items())
    return f"[{kind}:{identifier}{'; ' + suffix if suffix else ''}]"


def serialize_block(block: RepeatingBlock) -> str:
    fields = ",".join(block.fields)
    lines = [f"## {block.label} {_handle('block', block.id, items=block.count, fields=fields)}"]
    for item in block.items:
        if item.get("price"):
            price = str(item["price"])
            if item.get("was"):
                price += f" (was {item['was']})"
            extras = [str(item[key]) for key in ("offer", "variants") if item.get(key)]
            line = " — ".join([str(item.get("label") or "item"), price])
            if extras:
                line += " · " + " · ".join(extras)
        else:
            values = []
            for key, value in item.items():
                if key in {"id", "actions", "was", "offer", "variants"} or value in (None, "", []):
                    continue
                values.append(f"{value}")
            line = " — ".join(values) if values else "item"
        line += " " + _handle("item", str(item["id"]))
        for action in item.get("actions", []):
            line += " " + _handle(action.get("kind", "link"), action["id"], label=action["label"])
        lines.append(f"- {line}")
    if block.expand:
        lines.extend(("", _handle("expand", block.expand, remaining=max(0, block.count - len(block.items)))))
    if block.deferred_index:
        lines.extend(("", "More: " + " · ".join(f"{item_id} {label}" for item_id, label in block.deferred_index)))
    return "\n".join(lines)


def serialize_control_group(group: ControlGroup) -> str:
    options = " · ".join(group.options)
    return f"## {group.label} {_handle(group.kind, group.id, options=len(group.options))}\n{options}"


def serialize_page(*, title: str, session_id: str, page_id: str, revision: int,
                   expires_at: str, blocks: list[RepeatingBlock],
                   sections: list[dict[str, str]] | None = None,
                   media_ids: list[str] | None = None,
                   control_groups: list[ControlGroup] | None = None,
                   after_blocks: dict[str, str] | None = None) -> str:
    lines = [f"# {_clean(title) or 'Page'}", "", _handle("session", session_id),
             _handle("page", page_id), _handle("revision", str(revision)),
             _handle("expires", expires_at)]
    for section in sections or []:
        lines.extend(("", f"## {_clean(section['label'])} {_handle(section.get('kind', 'section'), section['id'])}"))
        if section.get("summary"):
            lines.append(_clean(section["summary"]))
    for block in blocks:
        lines.extend(("", serialize_block(block)))
        if after_blocks and block.id in after_blocks:
            lines.extend(("", after_blocks[block.id]))
    for group in control_groups or []:
        lines.extend(("", serialize_control_group(group)))
    if media_ids:
        lines.extend(("", "---", "Media: " + " ".join(_handle("media", media_id) for media_id in media_ids)))
    return "\n".join(lines).rstrip() + "\n"
