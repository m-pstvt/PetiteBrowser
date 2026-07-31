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
        self.current_url = ""
        FakeBrowser.instances.append(self)

    async def open(self):
        return self

    async def navigate(self, url):
        self.current_url = url
        return url + "#final"

    async def dismiss_cookie_consent(self):
        return False

    async def rendered_html(self):
        return "<html>rendered</html>"

    async def title(self):
        return "Example page"

    async def primary_content_text(self):
        return "Introduction Useful overview Details More information Read more"

    async def sampled_primary_blocks(self):
        return []

    async def visible_links(self):
        if self.current_url.endswith("/more"):
            return [{"label": "Another page", "href": "https://example.test/another"}]
        return [{"label": "Read more", "href": "https://example.test/more"}]

    async def screenshot(self):
        return b"viewport"

    async def sampled_viewport_screenshots(self):
        return b"first", b"second"

    async def sampled_viewport_links(self):
        return b"viewport", await self.visible_links(), b"second", []

    async def visible_accordion_controls(self):
        return [{"label": "More details", "selector": "[data-control=details]", "expanded": "false"}]

    async def sampled_accordion_controls(self):
        return await self.visible_accordion_controls()

    async def disclosure_text(self, selector):
        assert selector == "[data-control=details]"
        return "Details from the rendered DOM."

    async def expand_control(self, selector):
        assert selector == "[data-control=details]"

    async def close(self):
        self.closed = True


async def converter(html):
    assert html == "<html>rendered</html>"
    return "# Introduction\nUseful overview.\n\n## Details\nMore information."


async def reader(_image):
    return "Introduction Useful overview Details More information Read more"


def test_create_retains_browser_context_and_returns_compact_outline():
    FakeBrowser.instances = []
    now = datetime(2026, 7, 30, tzinfo=timezone.utc)
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, ocr_reader=reader, now=lambda: now)

    result = run(service.create(url="https://example.test"))

    assert result["session_id"].startswith("s_")
    assert result["page_id"] == "p_1"
    assert result["url"] == "https://example.test#final"
    assert [section["label"] for section in result["sections"]] == ["Introduction", "Details"]
    assert result["actions"] == [{"id": "l1", "kind": "link", "label": "Read more", "section_id": "s1"}]
    record = run(service.get(result["session_id"]))
    assert record.page.links == {"l1": "https://example.test/more"}
    assert record.links == {"l1": "https://example.test/more"}
    assert FakeBrowser.instances[0].closed is False


def test_expired_session_is_closed_and_inaccessible():
    FakeBrowser.instances = []
    clock = [datetime(2026, 7, 30, tzinfo=timezone.utc)]
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, ocr_reader=reader, now=lambda: clock[0])
    result = run(service.create(url="https://example.test"))
    clock[0] += SESSION_TTL

    with pytest.raises(SessionExpiredError):
        run(service.get(result["session_id"]))
    assert FakeBrowser.instances[0].closed is True


def test_create_closes_browser_when_markdown_conversion_fails():
    async def broken_converter(_html):
        raise RuntimeError("conversion unavailable")

    FakeBrowser.instances = []
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=broken_converter, ocr_reader=reader)

    with pytest.raises(RuntimeError, match="conversion unavailable"):
        run(service.create(url="https://example.test"))
    assert FakeBrowser.instances[0].closed is True

def test_ocr_samples_uses_current_session_browser_and_reader():
    async def reader(image):
        return image.decode().upper()

    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))
    assert run(service.ocr_samples(created["session_id"], "p_1")) == ("FIRST", "SECOND")


def test_follow_reuses_the_existing_browser_and_creates_a_new_page_revision():
    FakeBrowser.instances = []
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))

    followed = run(service.follow(created["session_id"], created["page_id"], "l1"))

    assert followed["page_id"] == "p_2"
    assert followed["url"] == "https://example.test/more#final"
    assert followed["session_id"] == created["session_id"]
    assert followed["actions"][0]["id"] == "l2"
    assert run(service.get(created["session_id"])).links == {
        "l1": "https://example.test/more",
        "l2": "https://example.test/another",
    }
    assert len(FakeBrowser.instances) == 1


def test_follow_can_reuse_a_link_from_an_older_page():
    FakeBrowser.instances = []
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))
    run(service.follow(created["session_id"], "p_1", "l1"))

    jumped = run(service.follow(created["session_id"], "p_2", "l1"))

    assert jumped["page_id"] == "p_3"
    assert jumped["actions"][0]["id"] == "l3"


def test_expand_reuses_the_browser_and_creates_a_fresh_revision():
    FakeBrowser.instances = []
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))

    assert created["controls"] == [{"id": "b1", "label": "More details", "kind": "disclosure"}]
    expanded = run(service.expand(created["session_id"], created["page_id"], "b1"))

    assert expanded["page_id"] == "p_2"
    assert expanded["controls"] == [{"id": "b2", "label": "More details", "kind": "disclosure"}]
    assert len(FakeBrowser.instances) == 1


class NavigationFakeBrowser(FakeBrowser):
    async def sampled_viewport_links(self):
        links = [{"label": "Home Decor", "href": "https://example.test/decor", "landmark": "nav"}]
        return b"viewport", links, b"second", []


def test_semantic_navigation_is_collapsed_even_when_it_scrolls_away():
    FakeBrowser.instances = []
    service = SessionService(browser_factory=NavigationFakeBrowser, markdown_converter=converter, ocr_reader=reader)

    created = run(service.create(url="https://example.test"))

    assert created["chrome"] == [{"id": "m1"}]
    assert "Home Decor [l1]" not in created["content"]
    assert "## Main menu [m1]" in created["content"]


def test_navigation_accordions_are_not_exposed_as_expandable_content():
    class NavigationControlBrowser(FakeBrowser):
        async def visible_accordion_controls(self):
            return [
                {"label": "Home Decor", "selector": "[data-control=nav]", "expanded": "false", "landmark": "nav"},
                {"label": "Product details", "selector": "[data-control=product]", "expanded": "false", "landmark": ""},
            ]

    service = SessionService(browser_factory=NavigationControlBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))

    assert created["controls"] == [{"id": "b1", "label": "Product details", "kind": "disclosure"}]


def test_link_styled_disclosures_are_registered_as_links_not_buttons():
    class ProductRangeBrowser(FakeBrowser):
        async def visible_accordion_controls(self):
            return [
                {"label": "Mug Set", "selector": "[data-control=range]", "expanded": "false", "href": "https://example.test/mug-set", "landmark": ""},
                {"label": "Overview", "selector": "[data-control=overview]", "expanded": "false", "href": "", "landmark": ""},
            ]

    service = SessionService(browser_factory=ProductRangeBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))

    assert {action["label"] for action in created["actions"]} == {"Read more", "Mug Set"}
    assert created["controls"] == [{"id": "b1", "label": "Overview", "kind": "disclosure"}]


def test_fragment_anchor_disclosure_remains_an_expandable_button():
    class FragmentControlBrowser(FakeBrowser):
        async def visible_accordion_controls(self):
            return [{"label": "Overview", "selector": "[data-control=overview]", "expanded": "false", "href": "https://example.test/#overview", "raw_href": "#overview", "landmark": ""}]

    service = SessionService(browser_factory=FragmentControlBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))

    assert created["controls"] == [{"id": "b1", "label": "Overview", "kind": "disclosure"}]


def test_tabs_have_t_ids_and_are_selected_in_the_same_session():
    class TabBrowser(FakeBrowser):
        async def visible_accordion_controls(self):
            return [{"label": "Large Bowl", "selector": "[data-control=tab]", "expanded": "false", "kind": "tab", "href": "", "landmark": ""}]

        async def expand_control(self, selector):
            assert selector == "[data-control=tab]"

    service = SessionService(browser_factory=TabBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))

    assert created["controls"] == [{"id": "t1", "label": "Large Bowl", "kind": "tab"}]
    selected = run(service.select_tab(created["session_id"], created["page_id"], "t1"))
    assert selected["page_id"] == "p_2"


def test_section_text_reads_only_requested_disclosure_dom_text():
    service = SessionService(browser_factory=FakeBrowser, markdown_converter=converter, ocr_reader=reader)
    created = run(service.create(url="https://example.test"))

    sections = run(service.section_text(created["session_id"], created["page_id"], ["b1"]))

    assert sections == [{"id": "b1", "label": "More details", "markdown": "Details from the rendered DOM."}]
