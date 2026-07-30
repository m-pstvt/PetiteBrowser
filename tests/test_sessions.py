import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from petite_browser.sessions import SESSION_TTL, SessionExpiredError, SessionService


def run(coroutine):
    return asyncio.run(coroutine)


class FakeBrowser:
    instances = []

    def __init__(self, *, viewport=None):
        self.viewport = viewport
        self.closed = False
        FakeBrowser.instances.append(self)

    async def open(self):
        return self

    async def navigate(self, url):
        return url + "#final"

    async def dismiss_cookie_consent(self):
        return False

    async def rendered_html(self):
        return "<html>rendered</html>"

    async def title(self):
        return "Example page"

    async def visible_links(self):
        return [{"label": "Read more", "href": "https://example.test/more"}]

    async def sampled_viewport_screenshots(self):
        return b"first", b"second"

    async def close(self):
        self.closed = True


async def converter(html):
    assert html == "<html>rendered</html>"
    return "# Introduction\nUseful overview.\n\n## Details\nMore information."


def test_create_retains_browser_context_and_returns_compact_outline():
    FakeBrowser.instances = []
    now = datetime(2026, 7, 30, tzinfo=timezone.utc)
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, now=lambda: now)

    result = run(service.create(url="https://example.test"))

    assert result["session_id"].startswith("s_")
    assert result["page_id"] == "p_1"
    assert result["url"] == "https://example.test#final"
    assert [section["label"] for section in result["sections"]] == ["Introduction", "Details"]
    assert result["actions"] == [{"id": "l1", "kind": "link", "label": "Read more", "section_id": "s1"}]
    record = run(service.get(result["session_id"]))
    assert record.page.links == {"l1": "https://example.test/more"}
    assert FakeBrowser.instances[0].closed is False


def test_expired_session_is_closed_and_inaccessible():
    FakeBrowser.instances = []
    clock = [datetime(2026, 7, 30, tzinfo=timezone.utc)]
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, now=lambda: clock[0])
    result = run(service.create(url="https://example.test"))
    clock[0] += SESSION_TTL

    with pytest.raises(SessionExpiredError):
        run(service.get(result["session_id"]))
    assert FakeBrowser.instances[0].closed is True


def test_create_closes_browser_when_markdown_conversion_fails():
    async def broken_converter(_html):
        raise RuntimeError("conversion unavailable")

    FakeBrowser.instances = []
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=broken_converter)

    with pytest.raises(RuntimeError, match="conversion unavailable"):
        run(service.create(url="https://example.test"))
    assert FakeBrowser.instances[0].closed is True

def test_ocr_samples_uses_current_session_browser_and_reader():
    async def reader(image):
        return image.decode().upper()

    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))
    assert run(service.ocr_samples(created["session_id"], "p_1")) == ("FIRST", "SECOND")
