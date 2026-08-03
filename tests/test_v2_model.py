from petite_browser.v2_model import ControlGroup, RepeatingBlock, serialize_block, serialize_control_group, serialize_page, word_excerpt


def test_repeating_block_keeps_item_fields_and_actions_together():
    output = serialize_block(RepeatingBlock(
        "g1", "Products", 2, ["title", "price", "actions"],
        [{"id": "i1", "label": "Trail shoes", "price": "£90", "actions": [{"id": "l1", "label": "View"}]}],
        "x1",
    ))

    assert "block:g1" in output
    assert "Trail shoes — £90" in output
    assert "item:i1" in output
    assert "link:l1; label:View" in output
    assert "expand:x1; remaining:1" in output


def test_word_excerpt_is_bounded_and_reports_actual_range():
    excerpt, start, end, total = word_excerpt("one two three four five six", 2, 3)

    assert (excerpt, start, end, total) == ("three four five", 2, 5, 6)


def test_control_group_compacts_repeated_options():
    output = serialize_control_group(ControlGroup("g7", "Search Material", ["Wood (481)", "Metal (216)"], "options"))

    assert output == "## Search Material [options:g7; options:2]\nWood (481) · Metal (216)"


def test_page_serialization_is_markdown_not_json():
    output = serialize_page(
        title="Products", session_id="s1", page_id="p1", revision=1,
        expires_at="2026-08-02T12:00:00+00:00",
        blocks=[RepeatingBlock("g1", "Products", 1, ["title"], [{"id": "i1", "label": "Book"}])],
    )

    assert output.startswith("# Products\n")
    assert "[session:s1]" in output
    assert '"session_id"' not in output


def test_page_serialization_can_place_detail_after_a_block():
    output = serialize_page(
        title="Products", session_id="s1", page_id="p1", revision=1,
        expires_at="2026-08-02T12:00:00+00:00",
        blocks=[RepeatingBlock("g1", "Products", 1, ["title"], [{"id": "i1", "label": "Book"}])],
        after_blocks={"g1": "## Product details\n\n- Dimensions [control:b1]"},
    )

    assert output.index("## Products") < output.index("## Product details")
