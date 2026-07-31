from petite_browser.link_filter import canonical_target, ocr_matched_label, unique_navigation_links


def test_drops_homepage_self_links_and_duplicate_destinations():
    links = [
        {"label": "Logo", "href": "https://example.test/"},
        {"label": "Home", "href": "https://example.test/#top"},
        {"label": "News", "href": "https://example.test/news"},
        {"label": "Latest news", "href": "https://example.test/news#latest"},
    ]
    assert unique_navigation_links(links, current_url="https://example.test") == [
        {"label": "News", "href": "https://example.test/news"},
    ]


def test_canonical_target_resolves_markdown_relative_links_against_the_page_url():
    assert canonical_target(
        "/products/1?ref=search#details", base_url="https://shop.example/search?q=massager"
    ) == "https://shop.example/products/1?ref=search"


def test_ocr_matched_label_returns_the_visible_prefix_from_the_dom_label():
    label = "AGARO Relaxo Electric Handheld Full Body Massager with 8 Massage Heads, 5 Mode & 6 Speed Settings"
    ocr = "AGARO Relaxo Electric Handheld Full Body Massager with 8 Massage Heads, 5 Mode & 6..."
    assert ocr_matched_label(label, ocr) == "AGARO Relaxo Electric Handheld Full Body Massager with 8 Massage Heads, 5 Mode & 6…"


def test_ocr_matched_label_tolerates_a_small_ocr_typo_but_rejects_unrelated_text():
    label = "Lifelong Corded Electric Handheld Full Body Massager With 4 Heads"
    assert ocr_matched_label(label, "Lifelong Corded Electric Handheld Full Body Massaqer") == (
        "Lifelong Corded Electric Handheld Full Body Massager…"
    )
    assert ocr_matched_label(label, "Different products are on this page") is None


def test_ocr_matched_label_prefers_an_early_identifying_span_in_grid_style_ocr():
    label = "AGARO Relaxo Electric Handheld Full Body Massager with 8 Massage Heads"
    ocr = "AGARO Relaxo Electric Handheld one two three four five six seven eight nine ten Full Body Massager with 8 Massage Heads"
    assert ocr_matched_label(label, ocr) == "AGARO Relaxo Electric Handheld…"


def test_retains_a_descriptive_same_page_anchor():
    links = [{"label": "19 Reviews", "href": "https://example.test/product#reviews"}]

    assert unique_navigation_links(links, current_url="https://example.test/product") == links
