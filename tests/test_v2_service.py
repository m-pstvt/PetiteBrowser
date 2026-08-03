from datetime import datetime, timezone

import asyncio

from petite_browser.v2_service import V2SessionService


def run(awaitable):
    return asyncio.run(awaitable)


class FakeV2Browser:
    def __init__(self, **kwargs):
        self.closed = False

    async def open(self):
        return self

    async def navigate(self, url):
        return url

    async def dismiss_transient_overlays(self):
        return {"cookie": False, "newsletter": False}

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

    async def visible_accordion_controls(self):
        return []

    async def sampled_accordion_controls(self):
        return [{"label": "Dimensions", "selector": "[data-control=dimensions]", "kind": "disclosure"}]

    async def disclosure_text(self, selector):
        return "Width: 90cm"

    async def visible_forms(self):
        return []

    async def close(self):
        self.closed = True


def test_v2_service_creates_markdown_without_ocr():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, output = run(service.create(url="https://example.test"))

    assert "[block:g1; items:2; fields:title,price,actions]" in output
    assert "Book — £10" in output
    assert "More: i2 Notebook" in output
    assert "## Main menu [menu:m1; options:1]" in output
    assert "## Filters [filters:f1; options:1]" in output
    assert "Legal" not in output
    recalled = run(service.items(session.id, session.page.id, ["i2"]))
    assert "## Notebook [item:i2; block:g1]" in recalled
    assert "Price: £15" in recalled
    assert "Offer: New" in recalled
    assert "Was: £20" in recalled
    assert "Variants: 2 Colours" in recalled
    expanded = run(service.expand(session.id, session.page.id, "x1"))
    assert "Notebook — £15 (was £20) · New · 2 Colours" in expanded
    assert "[media:m1]" in output
    assert "## Product details" in output
    assert "Dimensions [control:b1]" in output
    assert "one two three four five… [text:t1; words:42]" in output
    selected = run(service.text_range(session.id, session.page.id, "t1", start_word=5, word_count=3))
    assert "six seven eight" in selected
    assert "[text:t1; words:5-7/42]" in selected
    assert "application/json" not in output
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


def test_v2_service_control_returns_disclosure_content():
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, _ = run(service.create(url="https://example.test"))

    _, output = run(service.expand_control(session.id, session.page.id, "b1"))

    assert "## Dimensions [control:b1]" in output
    assert "Width: 90cm" in output
    run(service.close_all())
