import asyncio
from types import SimpleNamespace

import pytest

from petite_browser.markdown import MarkdownConversionError, clean_markdown, rendered_html_to_markdown


class FakeCrawler:
    def __init__(self, result):
        self.result = result
        self.url = None
        self.config = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def arun(self, *, url, config):
        self.url = url
        self.config = config
        return self.result



def run(coroutine):
    return asyncio.run(coroutine)

def test_converts_rendered_html_via_raw_scheme_without_a_second_navigation():
    crawler = FakeCrawler(SimpleNamespace(success=True, markdown="# Rendered page"))

    markdown = run(rendered_html_to_markdown(
        "<html><body><h1>Rendered page</h1></body></html>",
        crawler_factory=lambda: crawler,
        )
    )

    assert markdown == "# Rendered page"
    assert crawler.url == "raw:<html><body><h1>Rendered page</h1></body></html>"



def test_supports_crawl4ai_markdown_result_object():
    crawler = FakeCrawler(
        SimpleNamespace(success=True, markdown=SimpleNamespace(raw_markdown="# Page"))
    )

    assert run(rendered_html_to_markdown("<html></html>", crawler_factory=lambda: crawler)) == "# Page"



def test_reports_unsuccessful_conversion_without_leaking_html():
    crawler = FakeCrawler(SimpleNamespace(success=False, error_message="parser failed"))

    with pytest.raises(MarkdownConversionError, match="parser failed"):
        run(rendered_html_to_markdown("<html>secret</html>", crawler_factory=lambda: crawler))



def test_rejects_empty_html_before_starting_a_crawler():
    with pytest.raises(ValueError, match="non-empty"):
        run(rendered_html_to_markdown("  "))

def test_removes_script_like_image_alt_text_but_keeps_normal_images():
    markdown = "Sign in ![Profile Picture{function n\\(\\){window.onload=1}](blob:x) ![Map](map.png)"
    assert clean_markdown(markdown) == "Sign in  ![Map](map.png)"
