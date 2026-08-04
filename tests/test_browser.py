import asyncio

import pytest

from petite_browser.browser import BrowserSession, Viewport


def run(coroutine):
    return asyncio.run(coroutine)


class FakePage:
    def __init__(self):
        self.url = "about:blank"
        self.goto_calls = []

    async def goto(self, url, *, wait_until, timeout):
        self.goto_calls.append((url, wait_until, timeout))
        self.url = url + "/final"

    async def content(self):
        return "<html>rendered</html>"

    async def evaluate(self, script):
        return {
            "title": "Rendered page",
            "url": "https://example.test/final",
            "ready": "complete",
            "elements": 12,
            "text": "Heading\n\nBody text",
            "links": [{"label": "Details", "source": "https://example.test/details"}],
            "images": [{"alt": "Product view", "source": "https://example.test/image.jpg", "width": 640, "height": 480}],
        }

    async def screenshot(self, *, type):
        assert type == "png"
        return b"png"


class FakeContext:
    def __init__(self, page):
        self.page = page
        self.closed = False

    async def new_page(self):
        return self.page

    async def close(self):
        self.closed = True


class FakeBrowser:
    def __init__(self, context):
        self.context = context
        self.viewport = None

    async def new_context(self, *, viewport):
        self.viewport = viewport
        return self.context


    async def close(self):
        return None

class FakeChromium:
    def __init__(self, browser):
        self.browser = browser

    async def launch(self, *, headless):
        assert headless is True
        return self.browser


class FakePlaywright:
    def __init__(self, browser):
        self.chromium = FakeChromium(browser)


def make_session():
    page = FakePage()
    context = FakeContext(page)
    browser = FakeBrowser(context)
    return BrowserSession(viewport=Viewport(800, 600)), FakePlaywright(browser), page, context, browser


def test_opens_an_isolated_context_and_uses_its_page():
    session, playwright, page, _, browser = make_session()

    assert run(session.open(playwright=playwright)) is session
    assert session.page is page
    assert browser.viewport == {"width": 800, "height": 600}


def test_navigation_and_rendered_artifacts_use_current_page():
    session, playwright, page, _, _ = make_session()
    run(session.open(playwright=playwright))

    assert run(session.navigate("https://example.test")) == "https://example.test/final"
    assert page.goto_calls == [("https://example.test", "domcontentloaded", 30_000)]
    assert run(session.rendered_html()) == "<html>rendered</html>"
    diagnostic = run(session.diagnostic_markdown())
    assert "# Rendered page" in diagnostic
    assert "[ready:complete; elements:12; text-chars:18]" in diagnostic
    assert "- Details — https://example.test/details" in diagnostic
    assert "- Product view — 640×480 — https://example.test/image.jpg" in diagnostic
    assert run(session.screenshot()) == b"png"


def test_close_releases_context():
    session, playwright, _, context, _ = make_session()
    run(session.open(playwright=playwright))

    run(session.close())
    assert context.closed is True
    assert session.page is None


def test_rejects_invalid_viewports_and_urls():
    with pytest.raises(ValueError, match="viewport"):
        Viewport(100, 600)

    session, playwright, _, _, _ = make_session()
    run(session.open(playwright=playwright))
    with pytest.raises(ValueError, match="http"):
        run(session.navigate("file:///etc/passwd"))
