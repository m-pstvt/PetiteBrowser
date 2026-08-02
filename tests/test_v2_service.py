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

    async def rendered_html(self):
        return "<html></html>"

    async def title(self):
        return "Products"

    async def visible_links(self):
        return [{"label": "View", "href": "https://example.test/product"}]

    async def visible_repeating_blocks(self):
        return [{"label": "Products", "count": 2, "fields": ["title", "price", "actions"], "items": [{"label": "Book", "text": "Book £10", "fields": ["title", "price"], "actions": []}]}]

    async def visible_media(self):
        return [{"type": "img", "alt": "Cover", "source": "https://example.test/cover.jpg", "width": 100, "height": 100}]

    async def visible_accordion_controls(self):
        return []

    async def visible_forms(self):
        return []

    async def close(self):
        self.closed = True


def test_v2_service_creates_markdown_without_ocr():
    async def converter(_html):
        return "# Products\n\nA short description."

    service = V2SessionService(browser_factory=FakeV2Browser, markdown_converter=converter, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, output = run(service.create(url="https://example.test"))

    assert "[block:g1; items:2; fields:title,price,actions]" in output
    assert "Book — £10" in output
    assert "[media:m1]" in output
    assert "application/json" not in output
    run(service.close_all())
