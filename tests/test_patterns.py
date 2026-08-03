from petite_browser.patterns import find_repeated_patterns


def _card(title: str, *, badge: bool = False, colours: bool = False) -> dict:
    children = []
    if badge:
        children.append({"tag": "group", "sourceTag": "span", "text": "Sale", "label": "", "children": []})
    children.extend([
        {"tag": "img", "sourceTag": "img", "text": "", "label": title, "children": []},
        {"tag": "group", "sourceTag": "span", "text": title, "label": "", "children": []},
        {"tag": "group", "sourceTag": "span", "text": "£20", "label": "", "children": []},
    ])
    if colours:
        children.append({"tag": "group", "sourceTag": "span", "text": "3 colours", "label": "", "children": []})
    return {"tag": "li", "sourceTag": "li", "text": "", "label": "", "rect": [0, 0, 300, 420], "children": children}


def test_finds_variant_cards_with_lcs_core_and_optional_features():
    tree = {"tag": "ul", "sourceTag": "ul", "rect": [0, 0, 900, 900], "children": [
        _card("One", badge=True), _card("Two"), _card("Three", colours=True),
    ]}

    patterns = find_repeated_patterns(tree)

    assert len(patterns) == 1
    assert patterns[0]["items"] == 3
    assert patterns[0]["core"] == ["image", "text", "price"]
    assert set(patterns[0]["optional"]) == {"badge", "variants"}


def test_finds_regular_text_only_list_items():
    item = lambda: {"tag": "li", "sourceTag": "li", "text": "", "label": "", "rect": [0, 0, 200, 100], "children": [
        {"tag": "group", "sourceTag": "span", "text": "Headline", "label": "", "children": []},
        {"tag": "group", "sourceTag": "span", "text": "Summary", "label": "", "children": []},
        {"tag": "group", "sourceTag": "span", "text": "Today", "label": "", "children": []},
    ]}
    tree = {"tag": "ul", "sourceTag": "ul", "rect": [0, 0, 900, 300], "children": [item(), item(), item()]}

    patterns = find_repeated_patterns(tree)

    assert patterns[0]["items"] == 3
    assert patterns[0]["core"] == ["text", "text", "text"]
