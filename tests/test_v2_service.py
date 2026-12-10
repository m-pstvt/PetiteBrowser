from datetime import datetime, timezone

import asyncio
import re
import pytest

from petite_browser.v2_service import V2SessionService, _factor_repeated_phrases
from petite_browser.v3_graph import annotate_geometry, build_page_graph


def run(awaitable):
    return asyncio.run(awaitable)


class FakeV2Browser:
    def __init__(self, **kwargs):
        self.closed = False
        self.hydrations = 0

    async def open(self):
        return self

    async def navigate(self, url):
        return url

    async def dismiss_transient_overlays(self):
        return {"cookie": False, "newsletter": False}

    async def hydrate_lazy_content(self):
        self.hydrations += 1
        return {"attempted": False, "steps": 0, "markers_before": 0, "markers_after": 0}

    async def title(self):
        return "Products"

    async def visible_content_atoms(self):
        long_text = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty twenty-one twenty-two twenty-three twenty-four twenty-five twenty-six twenty-seven twenty-eight twenty-nine thirty thirty-one thirty-two thirty-three thirty-four thirty-five thirty-six thirty-seven thirty-eight thirty-nine forty forty-one forty-two"
        return [{"tag": "h1", "level": 1, "text": "Products"}, {"tag": "p", "level": None, "text": long_text}]

    async def dom_hierarchy(self, *, viewport_only=False, max_nodes=2000):
        return {"tag": "main", "role": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 600], "children": [{"tag": "article", "role": "", "label": "Lamp", "text": "", "state": "visible", "rect": [10, 10, 300, 200], "children": [{"tag": "span", "role": "", "label": "", "text": "£39", "state": "visible", "rect": [20, 40, 50, 20], "children": []}]}]}

    async def content_geometry(self, *, viewport_only=False, max_nodes=2000):
        return {"tag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 600], "children": [{"tag": "group", "label": "", "text": "", "state": "visible", "rect": [10, 10, 300, 200], "repeat": {"items": 4, "core": ["image", "text", "price"], "optional": ["heading"]}, "children": [{"tag": "h2", "label": "", "text": "Lamp", "state": "visible", "rect": [20, 20, 100, 30], "children": []}, {"tag": "p", "label": "", "text": "£39", "state": "visible", "rect": [20, 60, 50, 20], "children": []}]}]}

    async def visible_links(self):
        return [{"label": "View", "href": "https://example.test/product"}]

    async def navigation_links(self):
        return []

    async def visible_repeating_blocks(self):
        return [{"label": "Products", "count": 2, "fields": ["title", "price", "actions"], "items": [{"label": "Book", "text": "Book £10", "fields": ["title", "price"], "actions": []}]}]

    async def page_map_blocks(self):
        return [
            {"kind": "repeating_block", "region": "main", "label": "Products", "fields": ["title", "price", "actions"], "items": [
                {"label": "Book", "text": "Book £10", "metadata": {"price": "£10"}, "state": "visible", "fields": ["title", "price"], "rect": [0, 0, 100, 100], "actions": []},
                {"label": "Notebook", "text": "Notebook £15", "metadata": {"offer": "New", "price": "£15", "was": "£20", "variants": "2 Colours"}, "state": "offscreen", "fields": ["title", "price"], "rect": [0, 1900, 100, 100], "actions": []},
            ]},
            {"kind": "repeating_block", "region": "footer", "label": "Legal", "fields": ["actions"], "items": [{"label": "Terms", "text": "Terms", "state": "visible", "fields": ["actions"], "rect": [0, 0, 10, 10], "actions": []}]},
            {"kind": "menu", "region": "navigation", "label": "Main menu", "fields": ["actions"], "items": [{"label": "Home", "state": "visible"}, {"label": "Shop", "state": "visible"}]},
            {"kind": "options", "region": "sidebar", "label": "Search Colour", "fields": ["actions"], "items": [{"label": "Grey", "state": "visible"}]},
        ]

    async def visible_media(self):
        return [{"type": "img", "alt": "Cover", "source": "https://example.test/cover.jpg", "width": 100, "height": 100}]

    async def accessibility_tree(self, *, max_nodes=2000, include_ignored=False):
        return {
            "supported": True,
            "count": 4,
            "ignored_count": 1,
            "roots": ["r1"],
            "nodes": [
                {"id": "r1", "parent_id": "", "role": "RootWebArea", "name": "Products", "value": "", "description": "", "ignored": False, "properties": {}, "children": ["m1"]},
                {"id": "m1", "parent_id": "r1", "role": "main", "name": "", "value": "", "description": "", "ignored": False, "properties": {}, "children": ["h1", "i1"]},
                {"id": "h1", "parent_id": "m1", "role": "heading", "name": "Featured products", "value": "", "description": "", "ignored": False, "properties": {"level": 1}, "children": []},
                {"id": "i1", "parent_id": "m1", "role": "ignored", "name": "", "value": "", "description": "", "ignored": True, "properties": {}, "children": []},
            ],
        }

    async def diagnostic_markdown(self):
        return "# Full diagnostic\n"

    async def rendered_html(self):
        return "<html><body>Full diagnostic</body></html>"

    async def visible_accordion_controls(self):
        return []

    async def sampled_accordion_controls(self):
        return [{"label": "Dimensions", "selector": "[data-control=dimensions]", "kind": "disclosure", "rect": [20, 100, 100, 20]}]

    async def disclosure_text(self, selector):
        return "Width: 90cm"

    async def visible_forms(self):
        return []

    async def search_controls(self):
        return []

    async def close(self):
        self.closed = True


def test_v2_service_creates_markdown_without_ocr():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, output = run(service.create(url="https://example.test"))

    assert session.page.page_graph is not None
    assert session.page.page_graph.count == 4
    assert session.page.page_graph.roots == ["v1"]
    assert "Repeated items [block; items:4; fields:image,text,price]" in output
    assert "Lamp" in output
    assert "  - Dimensions [b1]" in output
    assert "Width: 90cm" in output
    assert "Main menu" not in output
    assert "Filters" not in output
    assert "Legal" not in output
    recalled = run(service.items(session.id, session.page.id, ["i2"]))
    assert "## Notebook [item:i2; block:g1]" in recalled
    assert "Price: £15" in recalled
    assert "Offer: New" in recalled
    assert "Was: £20" in recalled
    assert "Variants: 2 Colours" in recalled
    expanded = run(service.expand(session.id, session.page.id, "x1"))
    assert "Notebook — £15 (was £20) · New · 2 Colours" in expanded
    assert "[media:m1]" not in output
    assert "application/json" not in output
    assert session.browser.hydrations == 1
    run(service.close_all())


def test_v2_service_does_not_expose_carousel_tabs_as_expand_controls():
    class CarouselBrowser(FakeV2Browser):
        async def sampled_accordion_controls(self):
            return [
                {"label": "1", "selector": "[data-slide=1]", "kind": "carousel", "rect": [20, 100, 20, 20]},
                {"label": "2", "selector": "[data-slide=2]", "kind": "carousel", "rect": [45, 100, 20, 20]},
            ]

    service = V2SessionService(browser_factory=CarouselBrowser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, output = run(service.create(url="https://example.test"))

    assert "[b1]" not in output
    assert session.page.controls == {}
    run(service.close_all())


def test_v2_site_search_exposes_q_handle_and_returns_new_revision():
    class SearchBrowser(FakeV2Browser):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.query = ""

        async def search_controls(self):
            return [{
                "label": "Search products", "field_selector": "[data-search-field]",
                "submit_selector": "[data-search-submit]", "opener_selector": "",
                "form_selector": "[data-search-form]", "submit_mode": "button", "confidence": 0.95,
            }]

        async def execute_search(self, control, query):
            assert control["field_selector"] == "[data-search-field]"
            self.query = query
            return {"url": f"https://example.test/search?q={query.replace(' ', '+')}", "changed": True}

        async def title(self):
            return f"Results for {self.query}" if self.query else "Products"

        async def visible_content_atoms(self):
            return [{"tag": "h1", "level": 1, "text": f"Results for {self.query}" if self.query else "Products"}]

    service = V2SessionService(browser_factory=SearchBrowser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, output = run(service.create(url="https://example.test"))
    assert "Search: Search products [q1]" in output

    page_id = session.page.id
    session, searched = run(service.site_search(session.id, page_id, "q1", "Coffee Table"))

    assert session.page.id == "p2"
    assert session.page.url.endswith("q=Coffee+Table")
    assert "# Results for Coffee Table" in searched
    run(service.close_all())


def test_v2_site_search_rejects_invalid_query_without_revision_change():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.searches["q1"] = {"id": "q1", "label": "Search", "field_selector": "x"}
    page_id = session.page.id

    with pytest.raises(ValueError, match="INVALID_SEARCH_QUERY"):
        run(service.site_search(session.id, page_id, "q1", "   "))
    assert session.page.id == page_id and session.revision == 1
    run(service.close_all())


def test_v2_service_hierarchy_preserves_nested_dom_nodes():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    output = run(service.hierarchy(session.id, session.page.id))

    assert "- `main` role:main" in output
    assert "  - `article`" in output
    assert "    - `span`" in output
    assert "£39" in output
    run(service.close_all())


def test_v2_service_axtree_reports_roles_names_and_ignored_count():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    output = run(service.axtree(session.id, session.page.id))

    assert "accessibility tree" in output
    assert "[AXTree: exposed; nodes:4; ignored:1;" in output
    assert f"- {chr(96)}RootWebArea{chr(96)} Products" in output
    assert f"  - {chr(96)}main{chr(96)}" in output
    assert f"    - {chr(96)}heading{chr(96)} Featured products" in output
    assert f"- {chr(96)}ignored{chr(96)}" not in output
    run(service.close_all())


def test_v2_service_axtree_search_returns_matches_and_compact_parents():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    output = run(service.axtree_search(session.id, session.page.id, "featured products"))

    assert "accessibility search" in output
    assert "[AXSearch: featured products; matches:1;" in output
    assert "`heading` Featured products [ax:h1]" in output
    assert "parent `main`" in output
    assert "accessibility tree" not in output
    run(service.close_all())


def test_v2_service_returns_full_rendered_diagnostics():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    markdown, markdown_type = run(service.diagnostic_source(session.id, session.page.id, format="md"))
    html, html_type = run(service.diagnostic_source(session.id, session.page.id, format="html"))

    assert markdown == "# Full diagnostic\n"
    assert markdown_type == "text/markdown"
    assert html == "<html><body>Full diagnostic</body></html>"
    assert html_type == "text/html"
    run(service.close_all())


def test_v2_service_geometry_omits_controls_and_uses_document_coordinates():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    output = run(service.geometry(session.id, session.page.id))

    assert "content geometry" in output
    assert "coordinates:document pixels" in output
    assert "- `group` [visible; x:10, y:10, w:300, h:200]" in output
    assert "[repeating:items:4; core:image,text,price; optional:heading]" in output
    assert "Lamp" in output
    run(service.close_all())


def test_v2_service_patterns_reports_repeated_subtree_alignment():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    output = run(service.patterns(session.id, session.page.id))

    assert "repeated patterns" in output
    run(service.close_all())


def test_v2_service_projection_uses_rendered_geometry_and_shortens_text():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    output = run(service.projection(session.id, session.page.id))

    assert "# Products" in output
    assert "Repeated items" in output
    assert "Lamp" in output
    run(service.close_all())


def test_v2_projection_uses_ppg_collection_when_browser_repeat_metadata_is_absent():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    def card(index: int) -> dict:
        x = index * 260
        return {
            "tag": "article", "sourceTag": "article", "label": "", "text": "",
            "state": "visible", "rect": [x, 0, 240, 180], "children": [
                {"tag": "h2", "sourceTag": "h2", "label": "", "text": f"Product {index}",
                 "state": "visible", "rect": [x, 0, 180, 28], "children": []},
                {"tag": "p", "sourceTag": "p", "label": "", "text": f"£{index + 10}",
                 "state": "visible", "rect": [x, 36, 60, 20], "children": []},
            ],
        }

    geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "",
        "state": "visible", "rect": [0, 0, 780, 180],
        "children": [card(index) for index in range(3)],
    }
    session.page.geometry = geometry
    session.page.page_graph = build_page_graph(geometry, {})
    annotate_geometry(geometry, session.page.page_graph)

    output = service._markdown(session)

    assert "Repeated items" in output
    assert "Product 0" in output and "Product 1" in output and "Product 2" in output
    assert "£10" in output and "£11" in output and "£12" in output
    run(service.close_all())


def test_collection_preview_marks_complete_blocks_and_preserves_deferred_rows(monkeypatch):
    monkeypatch.setattr("petite_browser.v2_service.COLLECTION_PREVIEW_DEFER_CHARS", 1)
    service = V2SessionService(browser_factory=FakeV2Browser, graph_enabled=False, collection_preview=True)
    session, _ = run(service.create(url="https://example.test"))

    def block(y, label, count, total, declared=None):
        return {
            "tag": "div", "label": f"{label} collection", "state": "visible", "rect": [0, y, 600, 140],
            "repeat": {"items": total, "core": ["text", "price"], "indexes": list(range(count))},
            "children": [
                {"tag": "article", "state": "visible", "rect": [120 * i, y, 110, 100],
                 "children": [
                     {"tag": "h2", "text": f"{label} {i}" if declared is None else f"Item {i + 1} of {declared}: {label} {i}", "state": "visible",
                      "rect": [120 * i, y, 80, 20]},
                     {"tag": "p", "text": f"£{10 + i}", "state": "visible",
                      "rect": [120 * i, y + 24, 60, 20]},
                 ]}
                for i in range(count)
            ],
        }

    session.page.geometry = {
        "tag": "main", "state": "visible", "rect": [0, 0, 800, 650],
        "children": [
            block(20, "Primary", 4, 4), block(180, "Secondary", 3, 3),
            block(340, "Partial", 2, 3), block(490, "Advertised", 3, 3, declared=10),
        ],
    }
    output = service._markdown(session)
    assert "Items (4 captured)" in output
    assert "Primary 3 · £13" in output
    assert "Repeated items [block; items:3;" in output  # Partial collection.
    assert "Items (3 of 10 captured)" in output
    assert "Item 2 of 10: Advertised 1" in output
    assert "Secondary 0" not in output
    deferred = next(key for key, item in session.page.deferred.items() if item["kind"] == "collection_rows")
    assert f"[{deferred};items:3]" in output
    result = run(service.resolve(session.id, session.page.id, [f"{deferred}(all)"]))
    assert "Secondary 0 · £10" in result
    assert "Secondary 2 · £12" in result
    subset = run(service.resolve(session.id, session.page.id, [f"{deferred}(1,1)"]))
    assert "Secondary 1 · £11" in subset
    assert "Secondary 0" not in subset and "Secondary 2" not in subset
    service._collection_preview_defer = False
    inline = service._markdown(session)
    assert "Items (3 captured)" in inline
    assert "Secondary 0 · £10" in inline
    assert f"[{deferred};items:3]" not in inline
    service._collection_preview = False
    legacy = service._markdown(session)
    assert "Items (3 captured)" not in legacy
    for label, count in (("Primary", 4), ("Secondary", 3), ("Partial", 2)):
        for i in range(count):
            row = f"{label} {i} · £{10 + i}"
            assert row in inline and row in legacy
    run(service.close_all())


def test_v2_repeated_cards_prefer_visible_headline_over_generated_link_label():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.links.update({
        "l20": "https://example.test/story-one",
        "l21": "https://example.test/story-two",
        "l22": "https://example.test/story-three",
    })
    session.page.link_labels.update({"l20": "Story one", "l21": "Story two", "l22": "Story three"})
    cards = []
    for index, link_id in enumerate(("l20", "l21", "l22")):
        cards.append({
            "tag": "article", "sourceTag": "article", "label": "", "text": "",
            "state": "visible", "rect": [index * 320, 0, 300, 220],
            "children": [
                {
                    "tag": "a", "sourceTag": "a",
                    "label": f"Go to /story-{index + 1}", "text": "",
                    "link_id": link_id, "state": "visible", "rect": [index * 320, 0, 300, 120],
                    "children": [{
                        "tag": "img", "sourceTag": "img", "label": "Story illustration",
                        "media_id": f"m{index + 20}", "link_id": link_id,
                        "state": "visible", "rect": [index * 320, 0, 300, 120], "children": [],
                    }],
                },
                {
                    "tag": "a", "sourceTag": "a",
                    "label": f"Go to /story-{index + 1}",
                    "text": f"Visible headline {index + 1}", "link_id": link_id,
                    "state": "visible", "rect": [index * 320, 130, 300, 30], "children": [],
                },
            ],
        })
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "",
        "state": "visible", "rect": [0, 0, 640, 300],
        "repeats": [{"items": 3, "indexes": [0, 1, 2], "core": ["image", "text"], "kind": "content"}],
        "children": cards,
    }

    output = service._markdown(session)

    assert "Visible headline 1" in output and "[l20]" in output
    assert "Visible headline 2" in output and "[l21]" in output
    assert "Visible headline 3" in output and "[l22]" in output
    assert "Go to /story-1" not in output
    assert "Go to /story-2" not in output
    assert "Go to /story-3" not in output
    run(service.close_all())


def test_v2_projection_prefers_visible_text_for_ordinary_links():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.links["l30"] = "https://example.test/hero"
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "",
        "state": "visible", "rect": [0, 0, 800, 600],
        "children": [{
            "tag": "a", "sourceTag": "a", "label": "Go to /hero",
            "text": "Visible hero headline", "link_id": "l30",
            "state": "visible", "rect": [0, 0, 300, 30], "children": [],
        }],
    }

    output = service._markdown(session)

    assert "Visible hero headline" in output
    assert "Go to /hero" not in output
    assert "[l30]" in output
    run(service.close_all())


def test_v2_projection_places_linked_image_alt_and_media_handle_locally():
    class ImageBrowser(FakeV2Browser):
        async def content_geometry(self, *, viewport_only=False, max_nodes=2000):
            return {
                "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 600],
                "children": [{
                    "tag": "img", "sourceTag": "img", "label": "Sunset over Birmingham canals", "text": "",
                    "mediaSource": "https://images.example.test/birmingham.jpg",
                    "href": "https://example.test/gallery", "state": "visible", "rect": [20, 40, 640, 360], "children": [],
                }],
            }

        async def visible_links(self):
            return []

        async def visible_media(self):
            return []

    service = V2SessionService(browser_factory=ImageBrowser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, output = run(service.create(url="https://example.test"))

    assert "- Sunset over Birmingham canals [m1] [l1]" in output
    resolved = run(service.resolve(session.id, session.page.id, ["m1", "l1"]))
    assert "[m1] alt: Sunset over Birmingham canals · 640×360 · https://images.example.test/birmingham.jpg" in resolved
    assert "[l1] Sunset over Birmingham canals — https://example.test/gallery" in resolved
    run(service.close_all())


def test_v2_projection_suppresses_generic_image_alt_text():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 600],
        "children": [{"tag": "img", "sourceTag": "img", "label": "image", "media_id": "m1", "state": "visible", "rect": [0, 0, 100, 100], "children": []}],
    }

    assert "[m1]" not in service._markdown(session)
    run(service.close_all())


def test_v2_projection_deduplicates_shared_text_and_image_link():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.links = {"l9": "https://example.test/oak-table"}
    session.page.link_labels = {"l9": "Oak coffee table"}
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 600],
        "children": [
            {"tag": "a", "sourceTag": "a", "label": "", "text": "Oak coffee table", "link_id": "l9", "state": "visible", "rect": [0, 0, 300, 30], "children": []},
            {"tag": "img", "sourceTag": "img", "label": "Oak coffee table", "media_id": "m9", "link_id": "l9", "state": "visible", "rect": [0, 40, 300, 200], "children": []},
            {"tag": "img", "sourceTag": "img", "label": "Rear view with storage shelf", "media_id": "m10", "link_id": "l9", "state": "visible", "rect": [320, 40, 300, 200], "children": []},
        ],
    }

    output = service._markdown(session)

    assert "Oak coffee table [l9]" in output
    assert "[m9]" not in output
    assert "Rear view with storage shelf [m10]" in output
    assert output.count("[l9]") == 1
    run(service.close_all())


def test_v2_repeating_card_omits_duplicate_image_but_keeps_distinct_view():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    card = lambda y: {
        "tag": "article", "sourceTag": "article", "label": "", "text": "", "state": "visible", "rect": [0, y, 300, 300],
        "children": [
            {"tag": "h2", "sourceTag": "h2", "label": "", "text": "Oak coffee table", "state": "visible", "rect": [0, y, 200, 30], "children": []},
            {"tag": "img", "sourceTag": "img", "label": "Oak coffee table", "media_id": f"m{y + 1}", "state": "visible", "rect": [0, y + 40, 200, 150], "children": []},
            {"tag": "img", "sourceTag": "img", "label": "Rear view with storage shelf", "media_id": f"m{y + 2}", "state": "visible", "rect": [0, y + 40, 200, 150], "children": []},
        ],
    }
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 900, 900],
        "repeat": {"items": 3, "indexes": [0, 1, 2], "core": ["heading", "image"]},
        "children": [card(0), card(300), card(600)],
    }

    output = service._markdown(session)

    assert "Oak coffee table [m" not in output
    assert output.count("Rear view with storage shelf [m") == 3
    run(service.close_all())


def test_v2_fact_table_retains_media_handle_when_caption_repeats_alt():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.links = {"l9": "https://example.test/full-image"}
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 600],
        "children": [{
            "tag": "table", "sourceTag": "table", "label": "", "text": "", "state": "visible", "rect": [0, 0, 400, 300],
            "children": [{
                "tag": "tr", "sourceTag": "tr", "label": "", "text": "", "state": "visible", "rect": [0, 0, 400, 200],
                "children": [{
                    "tag": "td", "sourceTag": "td", "label": "", "text": "", "contentText": "Birmingham canal at sunset", "state": "visible", "rect": [0, 0, 400, 200],
                    "children": [{"tag": "img", "sourceTag": "img", "label": "Birmingham canal at sunset", "media_id": "m9", "link_id": "l9", "state": "visible", "rect": [0, 0, 400, 180], "children": []}],
                }],
            }],
        }],
    }

    output = service._markdown(session)

    assert "Birmingham canal at sunset" in output
    assert "[m9]" not in output
    run(service.close_all())


def test_v2_projection_formats_fact_tables_and_ignores_citation_fragments():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.links["l9"] = "https://example.test/works"
    session.page.link_labels["l9"] = "Full list"
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 600],
        "children": [
            {"tag": "table", "sourceTag": "table", "label": "", "text": "", "state": "visible", "rect": [0, 0, 300, 100], "children": [
                {"tag": "tbody", "sourceTag": "tbody", "label": "", "text": "", "state": "visible", "rect": [0, 0, 300, 100], "children": [
                    {"tag": "tr", "sourceTag": "tr", "label": "", "text": "", "state": "visible", "rect": [0, 0, 300, 30], "children": [
                        {"tag": "th", "sourceTag": "th", "label": "", "text": "Official name", "state": "visible", "rect": [0, 0, 100, 30], "children": []},
                        {"tag": "td", "sourceTag": "td", "label": "", "text": "Stonehenge", "state": "visible", "rect": [100, 0, 200, 30], "children": []},
                    ]},
                    {"tag": "tr", "sourceTag": "tr", "label": "", "text": "", "state": "visible", "rect": [0, 30, 300, 30], "children": [
                        {"tag": "th", "sourceTag": "th", "label": "", "text": "Works", "state": "visible", "rect": [0, 30, 100, 30], "children": []},
                        {"tag": "td", "sourceTag": "td", "label": "", "text": "Full list", "state": "visible", "rect": [100, 30, 200, 30], "children": [
                            {"tag": "a", "sourceTag": "a", "label": "", "text": "Full list", "link_id": "l9", "state": "visible", "rect": [100, 30, 70, 30], "children": []},
                        ]},
                    ]},
                    {"tag": "tr", "sourceTag": "tr", "label": "", "text": "", "state": "visible", "rect": [0, 60, 300, 30], "children": [
                        {"tag": "th", "sourceTag": "th", "label": "", "text": "Occupations", "state": "visible", "rect": [0, 60, 100, 30], "children": []},
                        {"tag": "td", "sourceTag": "td", "label": "", "text": "Actorfilm producer", "state": "visible", "rect": [100, 60, 200, 30], "children": [
                            {"tag": "span", "sourceTag": "span", "label": "", "text": "Actor", "state": "visible", "rect": [100, 60, 50, 30], "children": []},
                            {"tag": "span", "sourceTag": "span", "label": "", "text": "film producer", "state": "visible", "rect": [155, 60, 100, 30], "children": []},
                        ]},
                    ]},
                ]},
            ]},
            {"tag": "group", "sourceTag": "span", "label": "", "text": "[", "state": "visible", "rect": [0, 120, 10, 10], "children": []},
        ],
    }

    output = service._markdown(session)

    assert "- Quick facts" in output
    assert "  - Official name: Stonehenge" in output
    assert "  - Works: Full list [l9]" in output
    assert "  - Occupations: Actor · film producer" in output
    assert "\n- [\n" not in output
    run(service.close_all())


def test_v2_projection_does_not_count_column_header_as_data_row():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    def cell(tag, text, x):
        return {"tag": tag, "sourceTag": tag, "text": text, "state": "visible", "rect": [x, 0, 100, 30], "children": []}
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "state": "visible", "rect": [0, 0, 800, 300], "children": [
            {"tag": "table", "sourceTag": "table", "state": "visible", "rect": [0, 0, 400, 120], "children": [
                {"tag": "table", "sourceTag": "table", "state": "visible", "rect": [0, 0, 400, 30], "children": [
                    {"tag": "tr", "sourceTag": "tr", "state": "visible", "rect": [0, 0, 400, 30], "children": [
                        cell("td", "†", 0), cell("td", "Denotes films not yet released", 100),
                    ]},
                ]},
                {"tag": "tr", "sourceTag": "tr", "state": "visible", "rect": [0, 0, 400, 30], "children": [
                    cell("th", "Year", 0), cell("th", "Title", 100), cell("th", "Song", 200),
                ]},
                {"tag": "tr", "sourceTag": "tr", "state": "visible", "rect": [0, 30, 400, 30], "children": [
                    cell("td", "1999", 0), cell("td", "Hello Brother", 100), cell("td", "Chaandi Ke Daal Par", 200),
                ]},
            ]},
        ],
    }

    output = service._markdown(session)

    assert "- Quick facts [columns:Year,Title,Song]" in output
    assert "Note: † — Denotes films not yet released" in output
    assert "†: Denotes films not yet released" not in output
    assert "Year: Title" not in output
    assert "1999: Hello Brother · Chaandi Ke Daal Par" in output
    run(service.close_all())


def test_v2_deferred_table_rows_have_resolvable_x_ranges_without_shown_metadata():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    rows = []
    for index in range(15):
        rows.append({
            "tag": "tr", "sourceTag": "tr", "state": "visible", "rect": [0, index * 30, 400, 30], "children": [
                {"tag": "th", "sourceTag": "th", "text": f"Year {index}", "state": "visible", "rect": [0, index * 30, 100, 30], "children": []},
                {"tag": "td", "sourceTag": "td", "text": f"Film {index}", "state": "visible", "rect": [100, index * 30, 300, 30], "children": []},
            ],
        })
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "state": "visible", "rect": [0, 0, 800, 600], "children": [
            {"tag": "table", "sourceTag": "table", "state": "visible", "rect": [0, 0, 400, 450], "children": [
                {"tag": "tbody", "sourceTag": "tbody", "state": "visible", "rect": [0, 0, 400, 450], "children": rows},
            ]},
        ],
    }

    output = service._markdown(session)
    handle = re.search(r"3 more rows \[(x\d+);items:15\]", output).group(1)
    default = run(service.resolve(session.id, session.page.id, [handle]))
    selected = run(service.resolve(session.id, session.page.id, [f"{handle}(13,1)"]))
    all_rows = run(service.resolve(session.id, session.page.id, [f"{handle}(all)"]))

    assert "shown:" not in output
    assert "Year 12: Film 12" in default and "Year 14: Film 14" in default
    assert "Year 13: Film 13" in selected and "Year 12" not in selected
    assert "Year 0: Film 0" in all_rows and "Year 14: Film 14" in all_rows
    run(service.close_all())


def test_v2_service_control_returns_disclosure_content():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    _, output = run(service.expand_control(session.id, session.page.id, "b1"))

    assert "## Dimensions [b1]" in output
    assert "Width: 90cm" in output
    run(service.close_all())


def test_v2_service_does_not_serve_whole_page_again_when_disclosure_scope_is_unknown():
    class UnscopedBrowser(FakeV2Browser):
        async def disclosure_text(self, selector):
            return ""

        async def expand_control(self, selector):
            raise AssertionError("an unscoped disclosure must not be clicked")

    service = V2SessionService(browser_factory=UnscopedBrowser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    _, output = run(service.expand_control(session.id, session.page.id, "b1"))

    assert output == "## Dimensions [b1]\n\n[unavailable: isolated disclosure content not found]\n"
    assert session.revision == 1
    run(service.close_all())


def test_v2_service_deduplicates_controls_for_the_same_content_panel():
    class DuplicateControlBrowser(FakeV2Browser):
        async def sampled_accordion_controls(self):
            base = {
                "label": "Product details", "content_target": "product-panel",
                "kind": "disclosure", "rect": [20, 100, 100, 20],
            }
            return [
                {**base, "selector": "[data-control=panel]"},
                {**base, "selector": "[data-control=read-more]"},
            ]

    service = V2SessionService(browser_factory=DuplicateControlBrowser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    assert list(session.page.controls) == ["b1"]
    assert session.page.controls["b1"]["label"] == "Product details"
    run(service.close_all())


def test_v2_text_search_returns_one_result_or_handle_choices():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.text = {
        "t6": "Compact and stylish. Dimensions: 50 x 4.7 x 15cm.",
        "t7": "More dimensions are available in the product manual.",
    }

    one = run(service.text_search(session.id, session.page.id, "50 x 4.7"))
    many = run(service.text_search(session.id, session.page.id, "dimensions"))

    assert "Dimensions: 50 x 4.7 x 15cm" in one
    assert "[t6;w:0-8/9]" in one
    assert "[matches:3]" in many
    assert "[t6]" in many
    assert "[t7]" in many
    assert "Dimensions [b1]" in many
    run(service.close_all())


def test_v2_search_covers_offscreen_text_image_alt_and_link_metadata():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 3000],
        "children": [
            {"tag": "p", "sourceTag": "p", "label": "", "text": "Assembly instructions are beneath the product specifications.", "state": "below_viewport", "rect": [0, 2200, 500, 40], "children": []},
            {"tag": "img", "sourceTag": "img", "label": "Exploded assembly diagram", "media_id": "m8", "state": "below_viewport", "rect": [0, 2300, 500, 400], "children": []},
        ],
    }
    session.page.media = {"m8": {"type": "img", "alt": "Exploded assembly diagram", "source": "https://images.example.test/diagram.png", "width": 500, "height": 400}}
    session.page.links = {"l8": "https://example.test/warranty-information"}
    session.page.link_labels = {"l8": "Warranty information"}

    text_result = run(service.text_search(session.id, session.page.id, "beneath the product"))
    alt_result = run(service.text_search(session.id, session.page.id, "exploded assembly"))
    url_result = run(service.text_search(session.id, session.page.id, "warranty-information"))

    assert "Assembly instructions are beneath the product specifications." in text_result
    assert "Exploded assembly diagram" in alt_result and "[m8]" in alt_result
    assert "Warranty information" in url_result and "[l8]" in url_result
    run(service.close_all())


def test_v2_search_returns_definition_context_and_atomic_parent_skeleton():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.links["l9"] = "https://example.test/codec-options"
    session.page.link_labels["l9"] = "Codec options"
    description = (
        "Set the encoder time base. It is the fundamental unit of time in seconds "
        "in terms of which frame timestamps are represented."
    )
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "",
        "state": "visible", "rect": [0, 0, 800, 1200], "children": [{
            "tag": "article", "sourceTag": "article", "label": "", "text": "",
            "state": "visible", "rect": [0, 0, 800, 1200], "children": [
                {"tag": "h1", "sourceTag": "h1", "label": "", "text": "FFmpeg manual",
                 "state": "visible", "rect": [0, 0, 500, 40], "children": []},
                {"tag": "section", "sourceTag": "section", "label": "", "text": "",
                 "state": "visible", "rect": [0, 60, 800, 1000], "children": [
                    {"tag": "h2", "sourceTag": "h2", "label": "", "text": "Codec options",
                     "link_id": "l9", "state": "visible", "rect": [0, 60, 500, 35], "children": []},
                    {"tag": "dl", "sourceTag": "dl", "label": "", "text": "",
                     "state": "visible", "rect": [0, 110, 700, 300], "children": [
                        {"tag": "dt", "sourceTag": "dt", "label": "", "text": "time_base rational number",
                         "state": "visible", "rect": [0, 110, 300, 25], "children": []},
                        {"tag": "dd", "sourceTag": "dd", "label": "", "text": description,
                         "state": "visible", "rect": [20, 140, 680, 80], "children": []},
                    ]},
                ]},
            ],
        }],
    }

    output = run(service.text_search(session.id, session.page.id, "time_base"))

    assert "time_base rational number — Set the encoder time base." in output
    assert "[t" in output
    assert "Parent: Codec options [l9]" in output
    assert "Parent: FFmpeg manual" in output
    assert "Parent: Repeated" not in output
    run(service.close_all())


def test_v2_resolve_combines_text_link_and_media_handles():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.text = {"t6": "Dimensions: 50 x 4.7 x 15cm."}

    output = run(service.resolve(session.id, session.page.id, ["t6", "l1", "m1"]))

    assert "[t6] Dimensions: 50 x 4.7 x 15cm." in output
    assert "[l1] View — https://example.test/product" in output
    assert "[m1] alt: Cover · 100×100" in output
    run(service.close_all())


def test_v2_projection_merges_adjacent_paragraphs_before_shortening():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.text = {}
    session.next_text = 1
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 300],
        "children": [
            {"tag": "p", "sourceTag": "p", "label": "", "text": "one two three four five six seven eight nine ten", "state": "visible", "rect": [0, 0, 500, 40], "children": []},
            {"tag": "p", "sourceTag": "p", "label": "", "text": "eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty", "state": "visible", "rect": [0, 45, 500, 40], "children": []},
        ],
    }

    output = service._markdown(session)

    assert "one two three four five… [t1;w:20]" in output
    assert "\n- eleven twelve" not in output
    run(service.close_all())


def test_v2_projection_keeps_text_below_twenty_words_inline():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    text = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 300],
        "children": [{"tag": "p", "sourceTag": "p", "label": "", "text": text, "state": "visible", "rect": [0, 0, 500, 40], "children": []}],
    }

    output = service._markdown(session)

    assert text in output
    assert "[t" not in output
    run(service.close_all())


def test_v2_projection_orders_sections_by_rendered_position():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 600],
        "children": [
            {"tag": "section", "sourceTag": "section", "label": "", "text": "Second section", "state": "visible", "rect": [0, 300, 700, 200], "children": []},
            {"tag": "section", "sourceTag": "section", "label": "", "text": "First section", "state": "visible", "rect": [0, 50, 700, 200], "children": []},
        ],
    }

    output = service._markdown(session)

    assert output.index("First section") < output.index("Second section")
    run(service.close_all())


def test_v2_projection_preserves_inline_link_text_order_in_text_handle():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.text = {}
    session.next_text = 1
    full_text = (
        "Khan began his acting career with a supporting role in Biwi Ho To Aisi (1988), "
        "followed by his breakthrough in Maine Pyar Kiya (1989), which earned an award."
    )
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 300],
        "children": [{
            "tag": "p", "sourceTag": "p", "label": "",
            "text": "Khan began his acting career with a supporting role in (1988), followed by his breakthrough in (1989), which earned an award.",
            "contentText": full_text,
            "state": "visible", "rect": [0, 0, 700, 80],
            "children": [
                {"tag": "a", "sourceTag": "a", "label": "", "text": "Biwi Ho To Aisi", "link_id": "l1", "children": []},
                {"tag": "a", "sourceTag": "a", "label": "", "text": "Maine Pyar Kiya", "link_id": "l2", "children": []},
            ],
        }],
    }

    output = service._markdown(session)

    assert "Khan began his acting career… [t1;w:28]" in output
    assert session.page.text["t1"] == full_text
    run(service.close_all())


def test_v2_projection_merges_heading_and_identical_descendant_link():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    headline = "Misread as passive, the Gulf is quietly ending fifty years of dependence"
    session.page.links = {"l35": "https://example.test/opinion/gulf"}
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 600],
        "children": [{
            "tag": "section", "sourceTag": "section", "label": "", "text": "OPINION", "state": "visible", "rect": [0, 0, 700, 300],
            "children": [{
                "tag": "h3", "sourceTag": "h3", "label": "", "text": headline, "state": "visible", "rect": [0, 40, 600, 50],
                "children": [{"tag": "a", "sourceTag": "a", "label": "", "text": headline, "link_id": "l35", "state": "visible", "rect": [0, 40, 600, 50], "children": []}],
            }],
        }],
    }

    output = service._markdown(session)

    assert output.count(headline) == 1
    assert f"{headline} [l35]" in output
    run(service.close_all())


def test_v2_projection_suppresses_loading_only_below_viewport_nodes():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 4000],
        "children": [
            {"tag": "article", "sourceTag": "article", "label": "", "text": "", "state": "visible", "rect": [0, 0, 300, 300], "children": [
                {"tag": "h2", "sourceTag": "h2", "label": "", "text": "Cedar mugs", "state": "visible", "rect": [0, 0, 200, 30], "children": []},
            ]},
            {"tag": "img", "sourceTag": "img", "label": "Loading", "text": "", "state": "below_viewport", "rect": [0, 2000, 300, 300], "children": []},
            {"tag": "group", "sourceTag": "div", "label": "", "text": "", "state": "below_viewport", "rect": [0, 2400, 300, 300], "children": [
                {"tag": "span", "sourceTag": "span", "label": "", "text": "Loading…", "state": "below_viewport", "rect": [0, 2400, 100, 20], "children": []},
            ]},
        ],
    }

    output = service._markdown(session)

    assert "Cedar mugs" in output
    assert "Loading" not in output
    run(service.close_all())


def test_v2_projection_uses_one_below_viewport_section_and_indexes_primary_block():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    def product(index: int) -> dict:
        state = "visible" if index <= 3 else "below_viewport"
        y = 100 + index * 220
        return {
            "tag": "article", "sourceTag": "article", "label": "", "text": "", "state": state, "rect": [0, y, 600, 200],
            "children": [
                {"tag": "h2", "sourceTag": "h2", "label": "", "text": f"Product {index}", "state": state, "rect": [0, y, 300, 30], "children": [
                    {"tag": "a", "sourceTag": "a", "label": "", "text": f"Product {index}", "link_id": f"l{index}", "state": state, "rect": [0, y, 300, 30], "children": []},
                ]},
                {"tag": "p", "sourceTag": "p", "label": "", "text": f"£{index}", "state": state, "rect": [0, y + 40, 100, 20], "children": []},
                {"tag": "p", "sourceTag": "p", "label": "", "text": f"Description for product {index}", "state": state, "rect": [0, y + 70, 400, 20], "children": []},
            ],
        }

    products = [product(index) for index in range(1, 16)]
    session.page.links = {f"l{index}": f"https://example.test/products/{index}" for index in range(1, 16)}
    session.page.link_labels = {f"l{index}": f"Product {index}" for index in range(1, 16)}
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 5000],
        "children": [
            {"tag": "section", "sourceTag": "section", "label": "", "text": "Products", "state": "visible", "rect": [0, 50, 700, 3500],
             "repeat": {"items": 15, "indexes": list(range(15)), "core": ["heading", "image", "price"]}, "children": products},
            {"tag": "section", "sourceTag": "section", "label": "", "text": "Delivery information", "state": "below_viewport", "rect": [0, 3700, 700, 300], "children": []},
            {"tag": "section", "sourceTag": "section", "label": "", "text": "About the company", "state": "below_viewport", "rect": [0, 4100, 700, 300], "children": []},
        ],
    }

    output = service._markdown(session)

    assert output.count("[BV]") == 1
    assert "## Below viewport [BV]" in output
    assert "Delivery information" in output and "About the company" in output
    assert "Product 15 [l15]" in output
    assert "Description for product 3" in output
    assert "Description for product 15" not in output
    assert "more items [deferred]" not in output
    run(service.close_all())


def test_v2_projection_does_not_flatten_repeated_article_sections():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    section = lambda heading, subheading: {
        "tag": "group", "sourceTag": "div", "label": "", "text": "", "state": "visible", "rect": [0, 0, 700, 300], "children": [
            {"tag": "h2", "sourceTag": "h2", "label": "", "text": heading, "state": "visible", "rect": [0, 0, 500, 30], "children": []},
            {"tag": "p", "sourceTag": "p", "label": "", "text": "one two three four five six seven eight nine ten eleven twelve thirteen", "state": "visible", "rect": [0, 40, 500, 40], "children": []},
            {"tag": "h3", "sourceTag": "h3", "label": "", "text": subheading, "state": "visible", "rect": [0, 90, 500, 30], "children": []},
        ],
    }
    session.page.geometry = {"tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 900], "repeat": {"items": 3, "indexes": [0, 1, 2], "core": ["image", "heading", "text"]}, "children": [section("Early life", "Family"), section("Career", "Films"), section("Other work", "Charity")]}

    output = service._markdown(session)

    assert "Repeated items" not in output
    assert "Early life" in output
    assert "Career" in output
    run(service.close_all())


def test_v2_navigation_keeps_routes_contextual_and_links_session_stable():
    class NewsBrowser(FakeV2Browser):
        async def visible_links(self):
            return []

        async def navigation_links(self):
            return [
                {"label": "TV", "href": "https://news.test/tv?utm_source=header", "depth": 0, "visible": True},
                {"label": "Film", "href": "https://news.test/film", "depth": 0, "visible": True},
                {"label": "Business", "href": "https://news.test/business", "depth": 1, "visible": False},
                {"label": "On this page", "href": "https://news.test#section", "depth": 0, "visible": True},
                # Sticky/mobile copies should not inflate the route bar or tree.
                {"label": "TV", "href": "https://news.test/tv", "depth": 0, "visible": True},
            ]

        async def content_geometry(self, *, viewport_only=False, max_nodes=2000):
            def card(index):
                y = 100 + index * 160
                title = f"TV headline {index}"
                return {"tag": "article", "sourceTag": "article", "label": "", "text": "", "state": "visible", "rect": [0, y, 600, 140], "children": [
                    {"tag": "h2", "sourceTag": "h2", "label": "", "text": title, "href": f"https://news.test/story-{index}", "state": "visible", "rect": [0, y, 500, 30], "children": []},
                    {"tag": "a", "sourceTag": "a", "label": "", "text": "TV", "href": "https://news.test/tv", "state": "visible", "rect": [0, y + 40, 40, 20], "children": []},
                ]}
            return {"tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 800, 900],
                    "repeat": {"items": 3, "indexes": [0, 1, 2], "core": ["heading", "image", "text"]},
                    "children": [card(1), card(2), card(3)]}

    service = V2SessionService(browser_factory=NewsBrowser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, output = run(service.create(url="https://news.test"))

    assert "Routes: TV [l1] · Film [l2]" in output
    assert "More navigation [n1]" in output
    assert "## Main content" in output
    assert output.index("## Main content") > output.index("More navigation [n1]")
    assert "On this page" not in output
    assert output.count("TV [l1]") == 1
    assert output.count("[l1]") == 4  # route introduction plus one positional marker per card
    navigation = run(service.navigation(session.id, session.page.id, "n1"))
    assert navigation.count("TV [l1]") == 1
    assert "  - Business [l3]" in navigation
    assert "On this page" not in navigation

    session, second = run(service.follow(session.id, session.page.id, "l1"))
    assert session.page.id == "p2"
    assert "Routes: [l1] · [l2]" in second
    resolved = run(service.resolve(session.id, session.page.id, ["l1"]))
    assert "TV — https://news.test/tv" in resolved
    run(service.close_all())


def test_v2_carousel_shell_keeps_nested_cards_and_sibling_cta_separate():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    cards = []
    for index, title in enumerate(("Evelyn folding desk £30", "Dottie duvet £9", "Food containers £2.50")):
        link_id = f"l{index + 1}"
        session.page.links[link_id] = f"https://example.test/product/{index}"
        session.page.link_labels[link_id] = title
        cards.append({
            "tag": "group", "sourceTag": "group", "text": title, "state": "visible",
            "rect": [index * 120, 0, 110, 100], "link_id": link_id, "children": [],
        })
    nested = {
        "tag": "group", "sourceTag": "group", "state": "visible", "rect": [0, 40, 400, 120],
        "repeat": {"items": 3, "indexes": [0, 1, 2], "core": ["price", "image"], "kind": "content"},
        "children": cards,
    }
    session.page.geometry = {
        "tag": "group", "sourceTag": "group", "text": "", "state": "visible", "rect": [0, 0, 800, 300],
        "repeat": {"items": 3, "indexes": [0, 1, 2], "core": ["heading", "text"], "kind": "link_strip"},
        "children": [
            {"tag": "h2", "sourceTag": "h2", "text": "Top picks at great prices", "state": "visible", "rect": [0, 0, 300, 30], "children": []},
            {"tag": "section", "sourceTag": "section", "text": "", "state": "visible", "rect": [0, 35, 400, 140], "children": [nested]},
            {"tag": "a", "sourceTag": "a", "text": "Value for every room", "link_id": "l4", "state": "visible", "rect": [0, 190, 180, 30], "children": []},
        ],
    }
    session.page.links["l4"] = "https://example.test/value"
    session.page.link_labels["l4"] = "Value for every room"

    output = service._markdown(session)

    assert "Repeated links [strip; items:3; fields:heading,text]" not in output
    assert "Repeated items [block; items:3" in output
    assert "Evelyn folding desk" in output
    assert "Value for every room [l4]" in output
    run(service.close_all())


def test_v2_projection_rejoins_split_currency_price_spans():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible",
        "rect": [0, 0, 800, 600], "children": [{
            "tag": "group", "sourceTag": "div", "label": "", "text": "", "state": "visible",
            "rect": [0, 0, 400, 80], "children": [
                {"tag": "span", "sourceTag": "span", "text": "£", "label": "", "state": "visible", "rect": [0, 0, 10, 20], "children": []},
                {"tag": "span", "sourceTag": "span", "text": "21", "label": "", "state": "visible", "rect": [10, 0, 20, 20], "children": []},
                {"tag": "span", "sourceTag": "span", "text": ".", "label": "", "state": "visible", "rect": [30, 0, 4, 20], "children": []},
                {"tag": "span", "sourceTag": "span", "text": "69", "label": "", "state": "visible", "rect": [34, 0, 20, 20], "children": []},
            ],
        }],
    }

    output = service._markdown(session)

    assert "£21.69" in output
    assert "21 . 69" not in output
    assert "- ." not in output
    run(service.close_all())


def test_v2_repeating_carousel_diffs_template_and_uses_accessible_product_titles():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    def card(index: int, name: str, price: str) -> dict:
        link_id = f"l{20 + index}"
        return {"tag": "group", "sourceTag": "li", "label": "", "text": f"{index} / 3", "state": "visible", "rect": [index * 300, 0, 280, 400], "children": [
            {"tag": "a", "sourceTag": "a", "label": f"Select to navigate to {name}", "text": "", "link_id": link_id, "state": "visible", "rect": [index * 300, 0, 280, 400], "children": [
                {"tag": "group", "sourceTag": "div", "label": "", "text": "", "link_id": link_id, "state": "visible", "rect": [0, 0, 200, 40], "children": [
                    {"tag": "span", "sourceTag": "span", "label": "", "text": "Clarks School", "link_id": link_id, "state": "visible", "rect": [0, 0, 100, 20], "children": []},
                    {"tag": "span", "sourceTag": "span", "label": "", "text": name, "link_id": link_id, "state": "visible", "rect": [0, 20, 160, 20], "children": []},
                ]},
                {"tag": "span", "sourceTag": "span", "label": "", "text": "Kids School Shoes", "link_id": link_id, "state": "visible", "rect": [0, 50, 140, 20], "children": []},
                {"tag": "span", "sourceTag": "span", "label": "", "text": f"and now it's {price}: {price}", "link_id": link_id, "state": "visible", "rect": [0, 80, 140, 20], "children": []},
            ]},
        ]}

    cards = [card(1, "Feather Shine Kid", "£25.00"), card(2, "Dance Beam Kid", "£27.00"), card(3, "Daze Step Youth", "£48.00")]
    session.page.links.update({f"l{20 + index}": f"https://example.test/product-{index}" for index in range(1, 4)})
    session.page.link_labels.update({f"l{20 + index}": name for index, name in enumerate(("Feather Shine Kid", "Dance Beam Kid", "Daze Step Youth"), 1)})
    session.page.geometry = {"tag": "main", "sourceTag": "main", "label": "", "text": "", "state": "visible", "rect": [0, 0, 900, 500],
                             "repeat": {"items": 3, "indexes": [0, 1, 2], "core": ["image", "text", "price"]}, "children": cards}

    output = service._markdown(session)

    assert "Shared: Clarks School · Kids School Shoes" in output
    assert "Feather Shine Kid · £25.00 [l21]" in output
    assert "Dance Beam Kid · £27.00 [l22]" in output
    assert "Daze Step Youth · £48.00 [l23]" in output
    assert "Select to navigate" not in output
    assert "1 / 3" not in output
    run(service.close_all())


def test_v2_repeating_block_factors_shared_price_but_drops_from_template():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.geometry = {"tag": "ul", "sourceTag": "ul", "label": "", "text": "", "state": "visible", "rect": [0, 0, 900, 300],
                             "repeat": {"items": 3, "indexes": [0, 1, 2], "core": ["text", "price"]}, "children": [
        {"tag": "li", "sourceTag": "li", "label": "", "text": "", "state": "visible", "rect": [0, 0, 280, 250], "children": [
            {"tag": "span", "sourceTag": "span", "label": "", "text": "From", "state": "visible", "rect": [0, 0, 40, 20], "children": []},
            {"tag": "span", "sourceTag": "span", "label": "", "text": name, "state": "visible", "rect": [0, 30, 180, 20], "children": []},
            {"tag": "span", "sourceTag": "span", "label": "", "text": "£7", "state": "visible", "rect": [0, 60, 60, 20], "children": []},
        ]} for name in ("Deal One", "Deal Two", "Deal Three")
    ]}

    output = service._markdown(session)

    assert "Shared: £7" in output
    assert "From" not in output
    assert "Deal One" in output and "Deal Two" in output and "Deal Three" in output
    run(service.close_all())


def test_v2_projection_keeps_distinct_repeat_families_under_one_parent():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    categories = []
    cards = []
    for index, label in enumerate(("Digital Art", "Fan Art", "Photography"), start=1):
        link_id = f"l{index}"
        session.page.links[link_id] = f"https://example.test/category/{index}"
        session.page.link_labels[link_id] = label
        categories.append({
            "tag": "a", "sourceTag": "a", "label": "", "text": label, "link_id": link_id,
            "state": "visible", "rect": [(index - 1) * 120, 20, 110, 30], "children": [],
        })
    for index, label in enumerate(("Blue fox", "Magic potion", "Flowers"), start=4):
        link_id = f"l{index}"
        session.page.links[link_id] = f"https://example.test/art/{index}"
        session.page.link_labels[link_id] = label
        x = (index - 4) * 220
        cards.append({
            "tag": "article", "sourceTag": "article", "label": "", "text": "",
            "state": "visible", "rect": [x, 100, 200, 260], "children": [
                {"tag": "img", "sourceTag": "img", "label": f"{label}, visual art", "link_id": link_id,
                 "state": "visible", "rect": [x, 100, 200, 200], "children": []},
                {"tag": "a", "sourceTag": "a", "label": "", "text": label, "link_id": link_id,
                 "state": "visible", "rect": [x, 310, 200, 30], "children": []},
            ],
        })
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "",
        "state": "visible", "rect": [0, 0, 800, 500],
        "repeats": [
            {"items": 3, "indexes": [0, 1, 2], "core": ["text"], "kind": "link_strip", "confidence": 0.91},
            {"items": 3, "indexes": [3, 4, 5], "core": ["image", "text"], "kind": "content", "confidence": 0.93},
        ],
        "children": [*categories, *cards],
    }

    output = service._markdown(session)

    assert output.count("Repeated links [strip") == 1
    assert output.count("Repeated items [block") == 1
    assert "Digital Art [l1]" in output
    assert "Photography [l3]" in output
    assert "Blue fox" in output and "[l4]" in output
    assert "Flowers" in output and "[l6]" in output
    assert output.index("Repeated links [strip") < output.index("Repeated items [block")
    run(service.close_all())


def test_v2_projection_promotes_linked_cards_inside_repeated_layout_rows():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    rows = []
    item_number = 0
    for row_number in range(6):
        cards = []
        for column in range(4):
            item_number += 1
            link_id = f"l{item_number}"
            title = f"Artwork {item_number}"
            session.page.links[link_id] = f"https://example.test/art/{item_number}"
            session.page.link_labels[link_id] = title
            x, y = column * 190, row_number * 240
            cards.append({
                "tag": "a", "sourceTag": "a", "label": f"{title}, visual art", "text": "",
                "link_id": link_id, "state": "visible", "rect": [x, y, 180, 220], "children": [],
            })
        rows.append({
            "tag": "group", "sourceTag": "div", "label": "", "text": "",
            "state": "visible", "rect": [0, row_number * 240, 760, 220],
            "children": cards,
        })
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "",
        "state": "visible", "rect": [0, 0, 800, 1500],
        "repeat": {"items": 6, "indexes": [0, 1, 2, 3, 4, 5], "core": ["text"], "kind": "link_strip"},
        "children": rows,
    }

    output = service._markdown(session)

    assert "Repeated items [block; items:24; fields:image,text]" in output
    assert "Repeated links [strip; items:6" not in output
    assert "Artwork 1" in output and "[l1]" in output
    assert "Artwork 24" in output and "[l24]" in output
    assert "Artwork 1 · Artwork 2" not in output
    run(service.close_all())


def test_v2_projection_keeps_inline_link_repeats_inside_prose():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    prose = (
        "Khan began his acting career with a supporting role in Biwi Ho To Aisi, "
        "followed by his breakthrough in Maine Pyar Kiya and later appeared in "
        "Saajan, Karan Arjun, Hum Aapke Hain Koun and Biwi No.1."
    )
    links = []
    for index, label in enumerate(("Biwi Ho To Aisi", "Maine Pyar Kiya", "Saajan", "Karan Arjun", "Biwi No.1"), start=1):
        link_id = f"l{index}"
        session.page.links[link_id] = f"https://example.test/wiki/{index}"
        session.page.link_labels[link_id] = label
        links.append({
            "tag": "a", "sourceTag": "a", "label": "", "text": label, "link_id": link_id,
            "state": "visible", "rect": [index * 80, 40, 70, 20], "children": [],
        })
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "label": "", "text": "",
        "state": "visible", "rect": [0, 0, 800, 500], "children": [{
            "tag": "p", "sourceTag": "p", "label": "", "text": "", "contentText": prose,
            "state": "visible", "rect": [0, 20, 700, 100],
            "repeat": {"items": 5, "indexes": [0, 1, 2, 3, 4], "core": ["text"], "kind": "link_strip"},
            "children": links,
        }],
    }

    output = service._markdown(session)

    assert "Khan began his acting career… [t" in output
    assert "Repeated links" not in output
    assert "Biwi Ho To Aisi [l" not in output
    assert prose in session.page.text.values()
    run(service.close_all())


def test_v2_page_phrase_index_factors_repetition_across_unrelated_blocks():
    source = """# Offers

[revision:1]

- Save up to $500 on… [m1] [l1]
- Save up to $100 on tools [l2]
  - Save up to $70 on storage [l3]
- Category
  - Save up to $40 on paint [l4]
- Save up to $30 on fans [l5]
- Save up to $20 on garden [l6]
- Save up to $10 on lighting [l7]
- Save up to $5 on keys [l8]
"""

    output = _factor_repeated_phrases(source, media={
        "m1": {"alt": "Save up to $500 on select premium grills today"},
    })

    assert "[phrases: ~1=Save up to]" in output
    assert output.count("~1") == 9  # glossary plus eight occurrences
    assert output.count("Save up to") == 1
    assert "$500" in output and "$5" in output
    assert "~1 $500 on select premium… [m1] [l1]" in output


def test_v2_page_phrase_index_reuses_session_tags_without_repeating_glossary():
    source = """# Offers

[revision:1]

- Save up to $500 on grills [l1]
- Save up to $100 on tools [l2]
- Save up to $70 on storage [l3]
- Save up to $40 on paint [l4]
- Save up to $30 on fans [l5]
- Save up to $20 on lights [l6]
- Save up to $10 on keys [l7]
- Save up to $5 on paint [l8]
"""
    phrases = {}
    first = _factor_repeated_phrases(source, phrases=phrases)
    second = _factor_repeated_phrases("""# More offers

[revision:2]

- Save up to $9 on one item [l6]
""", phrases=phrases)

    assert phrases["~1"] == "Save up to"
    assert "[phrases: ~1=Save up to]" in first
    assert "~1 $9 on one item" in second
    assert "[phrases:" not in second


def test_v2_page_phrase_index_rejects_non_saving_short_repetition():
    source = """# Offers

[revision:1]

- Buy it now [l1]
- Buy it now [l2]
- Buy it now [l3]
- Buy it now [l4]
"""

    assert _factor_repeated_phrases(source) == source


def test_v2_below_viewport_section_gets_resolvable_x_handle_with_its_body():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "state": "visible", "rect": [0, 0, 800, 3000], "children": [
            {"tag": "h2", "sourceTag": "h2", "text": "Specifications", "state": "below_viewport", "rect": [0, 1900, 600, 40], "children": []},
            {"tag": "p", "sourceTag": "p", "text": "Width 90 cm and height 45 cm.", "state": "below_viewport", "rect": [0, 1950, 600, 60], "children": []},
        ],
    }

    output = service._markdown(session)
    handle = re.search(r"Specifications \[(x\d+)\]", output).group(1)
    resolved = run(service.resolve(session.id, session.page.id, [handle]))

    assert "Width 90 cm and height 45 cm." in resolved
    run(service.close_all())


def test_v2_deferred_repeat_resolves_selected_range_and_all_items():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    def item(label: str, y: int, *, price: bool = False) -> dict:
        children = [{"tag": "h2", "sourceTag": "h2", "text": label, "state": "visible", "rect": [0, y, 300, 30], "children": []}]
        if price:
            children.append({"tag": "p", "sourceTag": "p", "text": "£10", "state": "visible", "rect": [0, y + 35, 100, 20], "children": []})
        return {"tag": "li", "sourceTag": "li", "state": "visible", "rect": [0, y, 500, 60], "children": children}

    products = [item(f"Product {index}", 50 + index * 70, price=True) for index in range(3)]
    stories = [item(f"Story {index}", 500 + index * 50) for index in range(16)]
    session.page.geometry = {
        "tag": "main", "sourceTag": "main", "state": "visible", "rect": [0, 0, 800, 3000], "children": [
            {"tag": "ul", "sourceTag": "ul", "state": "visible", "rect": [0, 50, 600, 300], "children": products,
             "repeat": {"items": 3, "indexes": [0, 1, 2], "core": ["heading", "price"]}},
            {"tag": "ul", "sourceTag": "ul", "state": "visible", "rect": [0, 500, 600, 1000], "children": stories,
             "repeat": {"items": 16, "indexes": list(range(16)), "core": ["heading", "text"]}},
        ],
    }

    output = service._markdown(session)
    handle = re.search(r"\[(x\d+);items:16\]", output).group(1)
    selected = run(service.resolve(session.id, session.page.id, [f"{handle}(5,2)"]))
    all_items = run(service.resolve(session.id, session.page.id, [f"{handle}(all)"]))

    assert "Story 5" in selected and "Story 6" in selected and "Story 7" not in selected
    assert "Story 0" in all_items and "Story 15" in all_items
    run(service.close_all())


def test_v2_scroll_preserves_revision_and_previous_handles_while_returning_new_viewport():
    class ScrollBrowser(FakeV2Browser):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.scrolled = False

        async def scroll_viewport(self, *, screens=1):
            self.scrolled = True
            return {"before": 0, "after": 600, "height": 1800, "viewport": 600, "moved": True, "at_end": False}

        async def content_geometry(self, *, viewport_only=False, max_nodes=2000):
            first_state, second_state = ("above_viewport", "visible") if self.scrolled else ("visible", "below_viewport")
            return {"tag": "main", "sourceTag": "main", "state": "visible", "rect": [0, 0, 800, 1800], "children": [
                {"tag": "h2", "sourceTag": "h2", "text": "First viewport", "state": first_state, "rect": [0, 100, 600, 40], "children": []},
                {"tag": "h2", "sourceTag": "h2", "text": "Second viewport", "state": second_state, "rect": [0, 700, 600, 40], "children": []},
            ]}

    service = V2SessionService(browser_factory=ScrollBrowser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, initial = run(service.create(url="https://example.test"))
    session.page.text["t5"] = "Text captured before scrolling remains addressable."
    old_page_id = session.page.id
    output = run(service.resolve(session.id, old_page_id, ["scroll"]))
    previous_text = run(service.resolve(session.id, old_page_id, ["t5"]))

    assert "Continue [scroll]" in initial
    assert session.page.id == old_page_id == "p1" and session.revision == 1
    assert "Second viewport" in output and "First viewport" not in output
    assert "Continue [scroll]" in output
    assert "Text captured before scrolling remains addressable." in previous_text
    run(service.close_all())
