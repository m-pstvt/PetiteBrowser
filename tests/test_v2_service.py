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
    service = V2SessionService(browser_factory=FakeV2Browser, now=lambda: datetime(2026, 8, 2, tzinfo=timezone.utc))
    session, output = run(service.create(url="https://example.test"))

    assert "[block:g1; items:2; fields:title,price,actions]" in output
    assert "Book — £10" in output
    assert "[media:m1]" in output
    assert "one two three four five… [text:t1; words:42]" in output
    selected = run(service.text_range(session.id, session.page.id, "t1", start_word=5, word_count=3))
    assert "six seven eight" in selected
    assert "[text:t1; words:5-7/42]" in selected
    assert "application/json" not in output
    run(service.close_all())
