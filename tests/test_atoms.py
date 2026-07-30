from petite_browser.atoms import markdown_atoms


def test_splits_list_heading_link_and_image_into_independent_semantic_atoms():
    atoms = markdown_atoms("* ### [AFC president doubles down](https://example.test/article)\n![Decorative image](https://example.test/image.jpg)")
    assert [(atom.kind, atom.text, atom.href) for atom in atoms] == [("link", "AFC president doubles down", "https://example.test/article")]


def test_keeps_plain_text_separate_from_a_link_in_the_same_markdown_block():
    atoms = markdown_atoms("[Headline](https://example.test) Summary text")
    assert [(atom.kind, atom.text) for atom in atoms] == [("link", "Headline"), ("text", "Summary text")]
