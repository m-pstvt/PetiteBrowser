from petite_browser.outline import sections_from_markdown


def test_section_heading_does_not_expose_a_markdown_link_destination():
    sections = sections_from_markdown(
        "## [AGARO Relaxo Massager](https://shop.example/product?private=token)\nVisible description."
    )

    assert sections == [{"label": "AGARO Relaxo Massager", "summary": "Visible description."}]
