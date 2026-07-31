from petite_browser.compact import compact_page


def test_compact_page_uses_canonical_target_for_a_truncated_visible_link_label():
    markdown = "## [AGARO Relaxo Electric Handheld Full Body Massager](../product/1#title)\n"
    links = [{"label": "AGARO Relaxo Electric Handheld Full Body Massager", "href": "https://shop.example/product/1"}]

    output, registry = compact_page(
        markdown,
        "AGARO Relaxo Electric Handheld",
        links,
        page_url="https://shop.example/search?q=massager",
    )

    assert "AGARO Relaxo Electric Handheld… [l1]" in output
    assert registry == {"l1": "https://shop.example/product/1"}


def test_compact_page_retains_an_ocr_visible_dom_link_missing_from_crawl4ai_markdown():
    output, _ = compact_page(
        "## Product List\n",
        "Special Buy Set of 4 Stoneware Mugs",
        [{"label": "Special Buy Set of 4 Stoneware Mugs £5", "href": "https://shop.example/product/1"}],
        page_url="https://shop.example/search?q=mugs",
    )

    assert "Special Buy Set of 4 Stoneware Mugs… [l1]" in output


def test_compact_page_drops_stylesheet_noise():
    output, _ = compact_page(
        ".ot-sdk-cookie-policy{color:dimgray;font-size:16px;margin:1em;display:block}",
        "cookie policy",
        [],
        page_url="https://shop.example",
    )

    assert output == "\n"


def test_compact_page_hides_persistent_chrome_and_exposes_collapsed_controls():
    output, _ = compact_page(
        "[Lighting](https://shop.example/lighting)\nUseful page text",
        "Lighting Useful page text",
        [{"label": "Lighting", "href": "https://shop.example/lighting"}],
        page_url="https://shop.example",
        suppressed_link_ids={"l1"},
        controls=[{"id": "b1", "label": "Standard delivery"}],
    )

    assert "Lighting [l1]" not in output
    assert "Useful page text" in output
    assert "Standard delivery [b1]" in output


def test_compact_page_excludes_ocr_visible_header_promo_outside_primary_region():
    output, _ = compact_page(
        "students when you spend £60.\n\n# Coastal Dinner Set\n£30",
        "students when you spend 60 Coastal Dinner Set 30",
        [],
        page_url="https://shop.example",
        primary_content_text="Coastal Dinner Set £30",
    )

    assert "students" not in output
    assert "Coastal Dinner Set" in output


def test_compact_page_falls_back_to_an_ocr_visible_primary_dom_price():
    output, _ = compact_page(
        "# Coastal Set of 2 Mugs",
        "Coastal Set of 2 Mugs £5",
        [],
        page_url="https://shop.example",
        primary_content_text="Coastal Set of 2 Mugs £5",
        primary_blocks=[{"text": "£5", "tag": "h2"}],
    )

    assert "## £5" in output


def test_product_h1_envelope_preserves_price_rating_and_review_link_together():
    markdown = "# Coastal Set of 2 Mugs\n## £5\n5[19 Reviews](#product_reviews)\n"
    output, _ = compact_page(
        markdown,
        "Coastal Set of 2 Mugs £5 5 19 Reviews",
        [{"label": "19 Reviews", "href": "https://shop.example/product#product_reviews"}],
        page_url="https://shop.example/product",
        link_ids={"https://shop.example/product#product_reviews": "l1"},
        primary_content_text="Coastal Set of 2 Mugs £5 5 19 Reviews",
    )

    assert "# Coastal Set of 2 Mugs" in output
    assert "## £5" in output
    assert "5 · 19 Reviews [l1]" in output
