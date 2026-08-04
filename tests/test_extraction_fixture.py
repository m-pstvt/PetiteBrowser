from html.parser import HTMLParser
import json
from pathlib import Path
import re


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "pages"


class VisibleTextParser(HTMLParser):
    block_tags = {"article", "figcaption", "footer", "h1", "h2", "header", "li", "main", "nav", "p", "section", "td", "th", "tr"}

    def __init__(self) -> None:
        super().__init__()
        self.hidden_depth = 0
        self.visible: list[str] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if self.hidden_depth or "hidden" in attributes or attributes.get("aria-hidden") == "true":
            self.hidden_depth += 1
        if tag in self.block_tags:
            (self.hidden if self.hidden_depth else self.visible).append(" ")

    def handle_endtag(self, tag):
        if tag in self.block_tags:
            (self.hidden if self.hidden_depth else self.visible).append(" ")
        if self.hidden_depth:
            self.hidden_depth -= 1

    def handle_data(self, data):
        (self.hidden if self.hidden_depth else self.visible).append(data)


def test_wikipedia_fixture_contains_declared_visible_and_hidden_evidence():
    html = (FIXTURE_DIR / "inspectors_teeth.html").read_text(encoding="utf-8")
    expected = json.loads((FIXTURE_DIR / "inspectors_teeth.expected.json").read_text(encoding="utf-8"))
    parser = VisibleTextParser()
    parser.feed(html)
    visible = re.sub(r"\s+", " ", "".join(parser.visible)).strip()
    hidden = re.sub(r"\s+", " ", "".join(parser.hidden)).strip()

    for text in expected["required_visible_text"] + expected["boilerplate_text"] + expected["deferred_text"]:
        assert text in visible
    for text in expected["hidden_text"]:
        assert text not in visible
        assert text in hidden


def test_wikipedia_fixture_records_source_and_license():
    metadata = json.loads((FIXTURE_DIR / "inspectors_teeth.metadata.json").read_text(encoding="utf-8"))
    assert metadata["source_url"].startswith("https://en.wikipedia.org/wiki/")
    assert metadata["license_url"] == "https://creativecommons.org/licenses/by-sa/4.0/"
    assert metadata["fixture_kind"] == "reduced structural snapshot"
