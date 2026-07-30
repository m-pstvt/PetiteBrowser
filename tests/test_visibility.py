from petite_browser.visibility import classify_sections, compact_markdown, split_sections


def test_splits_crawl_markdown_into_semantic_sections():
    sections = split_sections("Opening text\n\n# Products\nVisible items\n\n## Help\nContact us")
    assert [section.heading for section in sections] == [None, "Products", "Help"]


def test_filters_sections_not_supported_by_sampled_ocr_and_removes_url_destinations():
    markdown = "# Products\n![Decorative shoe](shoe.png) [Red shoes](https://shop.test/shoes) £20\n\n# Hidden language menu\nDeutsch Italiano Nederlands Svenska"
    evidence = classify_sections(markdown, ["Products Red shoes £20", "Products Red shoes"])

    assert [item.status for item in evidence] == ["visible", "hidden_or_collapsed"]
    assert compact_markdown(evidence) == "# Products\n\nRed shoes £20\n"


def test_keeps_short_or_heading_matched_sections_as_uncertain_instead_of_deleting_them():
    evidence = classify_sections("# Error\nTry again", ["Error"])
    assert evidence[0].status == "uncertain"
