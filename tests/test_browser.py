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


class SearchLocator:
    def __init__(self, *, visible=False):
        self.visible = visible
        self.scrolled = False
        self.filled = None
        self.pressed = None
        self.clicked = False

    @property
    def first(self):
        return self

    async def is_visible(self):
        return self.visible

    async def scroll_into_view_if_needed(self, *, timeout):
        self.scrolled = True
        self.visible = True

    async def fill(self, value):
        self.filled = value

    async def press(self, value):
        self.pressed = value

    async def is_enabled(self):
        return True

    async def click(self, *, timeout):
        self.clicked = True


class SearchPage(FakePage):
    def __init__(self):
        super().__init__()
        self.field = SearchLocator(visible=False)

    def locator(self, selector):
        return self.field

    async def evaluate(self, script):
        return ""

    async def wait_for_timeout(self, delay):
        return None


def test_execute_search_falls_back_to_get_search_url_when_submit_does_not_navigate():
    class GetSearchPage(SearchPage):
        def __init__(self):
            super().__init__()
            self.url = "https://example.test/search?q=old"

        async def evaluate(self, script, *args):
            if "URLSearchParams" in script:
                return True
            if "new URL" in script:
                return "https://example.test/search?q=table+lamp"
            return ""

    session = BrowserSession()
    page = GetSearchPage()
    session.page = page

    result = run(session.execute_search({
        "field_selector": "[data-search-field]",
        "submit_selector": "",
        "opener_selector": "",
        "form_selector": "[data-search-form]",
        "form_method": "GET",
        "query_param": "q",
        "submit_mode": "form",
    }, "table lamp"))

    assert result["changed"] is True
    assert page.goto_calls[-1][0] == "https://example.test/search?q=table+lamp"


def test_execute_search_falls_back_to_get_when_submit_click_is_intercepted():
    class InterceptedLocator(SearchLocator):
        async def click(self, *, timeout):
            raise RuntimeError("pointer intercepted")

    class InterceptedPage(SearchPage):
        def __init__(self):
            super().__init__()
            self.submit = InterceptedLocator(visible=True)
            self.field.visible = True
            self.url = "https://example.test/home"

        def locator(self, selector):
            return self.submit if "submit" in selector else self.field

        async def evaluate(self, script, *args):
            if "new URL" in script:
                return "https://example.test/gsearch?q=taxonomy"
            return ""

    session = BrowserSession()
    page = InterceptedPage()
    session.page = page
    result = run(session.execute_search({
        "field_selector": "[data-search-field]",
        "submit_selector": "[data-search-submit]",
        "form_action": "https://example.test/gsearch",
        "form_method": "GET",
        "query_param": "q",
    }, "taxonomy"))

    assert result["changed"] is True
    assert page.goto_calls[-1][0] == "https://example.test/gsearch?q=taxonomy"


def test_execute_search_clicks_opener_and_rediscovers_mounted_field():
    class MountedSearchPage(SearchPage):
        def __init__(self):
            super().__init__()
            self.opener = SearchLocator(visible=True)

        def locator(self, selector):
            return self.opener if "opener" in selector else self.field

        async def search_controls(self):
            assert self.opener.clicked is True
            self.field.visible = True
            return [{
                "label": "Search",
                "field_selector": "[data-search-field]",
                "submit_selector": "",
                "opener_selector": "",
                "form_selector": "",
                "submit_mode": "enter",
                "form_method": "GET",
                "query_param": "q",
                "readonly": False,
            }]

    session = BrowserSession()
    page = MountedSearchPage()
    session.page = page
    session.search_controls = page.search_controls

    result = run(session.execute_search({
        "field_selector": "",
        "submit_selector": "",
        "opener_selector": "[data-search-opener]",
        "label": "Click here to search",
    }, "earthquake"))

    assert result["changed"] is False
    assert page.opener.clicked is True
    assert page.field.filled == "earthquake"
    assert page.field.pressed == "Enter"


def test_execute_search_restores_an_offscreen_registered_field():
    session = BrowserSession()
    page = SearchPage()
    session.page = page

    result = run(session.execute_search({
        "field_selector": "[data-search-field]",
        "submit_selector": "",
        "opener_selector": "",
        "label": "Wikipedia search",
    }, "Stonehenge"))

    assert result["changed"] is False
    assert page.field.scrolled is True
    assert page.field.filled == "Stonehenge"
    assert page.field.pressed == "Enter"

def test_wait_for_content_settle_waits_for_stable_semantic_signature():
    class SettlingPage:
        def __init__(self):
            self.states = iter([
                {"supported": True, "signature": "old", "ready": False, "loading": True},
                {"supported": True, "signature": "new", "ready": True, "loading": True},
                {"supported": True, "signature": "new", "ready": True, "loading": False},
                {"supported": True, "signature": "new", "ready": True, "loading": False},
            ])
            self.waits = 0

        async def evaluate(self, script, *args):
            return next(self.states)

        async def wait_for_timeout(self, delay):
            self.waits += 1

    session = BrowserSession()
    page = SettlingPage()
    session.page = page

    result = run(session.wait_for_content_settle(
        previous_signature="old", poll_ms=100, stable_polls=2, timeout_ms=1_000
    ))

    assert result["settled"] is True
    assert result["timed_out"] is False
    assert result["signature"] == "new"
    assert page.waits == 3


def test_accessibility_tree_normalizes_chromium_ax_nodes():
    class Cdp:
        detached = False

        async def send(self, method, params):
            assert method == "Accessibility.getFullAXTree"
            assert params == {"depth": -1}
            return {
                "nodes": [
                    {
                        "nodeId": "1",
                        "role": {"type": "role", "value": "RootWebArea"},
                        "name": {"type": "computedString", "value": "Example"},
                        "childIds": ["2"],
                        "ignored": False,
                    },
                    {
                        "nodeId": "2",
                        "parentId": "1",
                        "role": {"type": "role", "value": "heading"},
                        "name": {"type": "computedString", "value": "Hello"},
                        "properties": [{"name": "focusable", "value": {"type": "boolean", "value": True}}],
                        "ignored": False,
                        "backendDOMNodeId": 17,
                    },
                ]
            }

        async def detach(self):
            self.detached = True

    class Context:
        def __init__(self):
            self.cdp = Cdp()

        async def new_cdp_session(self, page):
            return self.cdp

    session = BrowserSession()
    session.page = object()
    session.context = Context()

    tree = run(session.accessibility_tree(max_nodes=100))

    assert tree["supported"] is True
    assert tree["roots"] == ["1"]
    assert tree["count"] == 2
    assert tree["nodes"][1]["role"] == "heading"
    assert tree["nodes"][1]["backend_dom_node_id"] == 17
    assert tree["nodes"][1]["properties"]["focusable"] is True
    assert session.context.cdp.detached is True


def test_disclosure_click_falls_back_to_force_for_pointer_intercepting_overlay():
    class OverlayLocator:
        def __init__(self):
            self.calls = []

        async def click(self, *, timeout, force=False):
            self.calls.append({"timeout": timeout, "force": force})
            if not force:
                raise RuntimeError("TimeoutError: dialog intercepts pointer events")

        async def get_attribute(self, name):
            return "false"

    class OverlayPage:
        def __init__(self):
            self.control = OverlayLocator()

        def locator(self, selector):
            return self.control

        async def wait_for_timeout(self, delay):
            return None

    session = BrowserSession()
    page = OverlayPage()
    session.page = page

    run(session.expand_control("[data-control=dimensions]"))

    assert page.control.calls == [
        {"timeout": 5_000, "force": False},
        {"timeout": 5_000, "force": True},
    ]
