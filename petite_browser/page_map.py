"""Private full-DOM map used to produce compact viewport-first v2 output."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class PageMapItem:
    id: str
    block_id: str
    label: str
    text: str
    state: str
    fields: list[str]
    rect: tuple[int, int, int, int]
    actions: list[dict[str, str]] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def visible(self) -> bool:
        return self.state == "visible"


@dataclass
class PageMapBlock:
    id: str
    kind: str
    label: str
    fields: list[str]
    items: list[PageMapItem] = field(default_factory=list)
    expand_id: str | None = None

    @property
    def count(self) -> int:
        return len(self.items)

    @property
    def visible_items(self) -> list[PageMapItem]:
        return [item for item in self.items if item.visible]

    @property
    def deferred_items(self) -> list[PageMapItem]:
        return [item for item in self.items if not item.visible]


@dataclass
class PageMap:
    blocks: dict[str, PageMapBlock] = field(default_factory=dict)
    items: dict[str, PageMapItem] = field(default_factory=dict)
    expansions: dict[str, str] = field(default_factory=dict)

    def add_block(self, block: PageMapBlock) -> None:
        self.blocks[block.id] = block
        for item in block.items:
            self.items[item.id] = item
        if block.expand_id:
            self.expansions[block.expand_id] = block.id

    def block_for_expansion(self, handle_id: str) -> PageMapBlock | None:
        block_id = self.expansions.get(handle_id)
        return self.blocks.get(block_id) if block_id else None


def item_details(item: PageMapItem) -> dict[str, Any]:
    """Return compact, local fields without breaking item ownership."""
    result: dict[str, Any] = {"id": item.id, "label": item.label}
    for key in ("offer", "price", "was", "variants"):
        if item.metadata.get(key):
            result[key] = item.metadata[key]
    if "price" in item.fields and "price" not in result:
        result["price"] = next((part for part in item.text.split() if any(symbol in part for symbol in "$£€")), "")
    if "rating" in item.fields:
        result["rating"] = "rating"
    if "availability" in item.fields:
        result["availability"] = "availability"
    if item.actions:
        result["actions"] = item.actions
    return result
