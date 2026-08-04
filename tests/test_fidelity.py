from petite_browser.fidelity import (
    TextAtom,
    aligned_similarity,
    fidelity_report,
    geometry_atoms,
    levenshtein_similarity,
    markdown_atoms,
    normalize_text,
)


def test_normalize_text_keeps_anchor_label_and_factual_symbols():
    assert normalize_text("Earth uses [£37](https://example.test).") == "earth uses £37"


def test_levenshtein_similarity_is_normalized():
    assert levenshtein_similarity("World Federation", "World Federation") == 1
    assert levenshtein_similarity("World Federation", "World Confederation") > 0.7


def test_aligned_similarity_finds_reference_inside_merged_paragraph():
    merged = "An earlier paragraph. Earth is led by the World Federation. A later paragraph."
    assert aligned_similarity("Earth is led by the World Federation.", merged) == 1


def test_markdown_atoms_preserve_inline_link_position():
    atoms = markdown_atoms("## Setting\n\nEarth is led by the [World Federation](https://example.test).")
    assert [(atom.kind, atom.text) for atom in atoms] == [
        ("heading", "Setting"),
        ("paragraph", "Earth is led by the World Federation."),
    ]


def test_markdown_atoms_exclude_short_link_only_navigation_by_default():
    assert markdown_atoms("- [Read](https://example.test/read)\n- Actual unlinked fact") == [
        TextAtom("list_item", "Actual unlinked fact", "markdown:[1, 2]", 0.0)
    ]


def test_markdown_atoms_group_table_cells_as_one_row():
    atoms = markdown_atoms("| Name | Value |\n| --- | --- |\n| Leader | Brazil |")
    assert [(atom.kind, atom.text) for atom in atoms] == [
        ("table_row", "Name · Value"),
        ("table_row", "Leader · Brazil"),
    ]


def test_geometry_atoms_expose_paragraph_and_heading_without_wrapper_duplicate():
    tree = {
        "tag": "main",
        "children": [
            {"tag": "h2", "sourceTag": "h2", "text": "Setting", "children": []},
            {
                "tag": "p",
                "sourceTag": "p",
                "text": "Earth is led by the",
                "children": [{"tag": "a", "sourceTag": "a", "text": "World Federation", "children": []}],
            },
        ],
    }
    atoms = geometry_atoms(tree)
    assert [(atom.kind, atom.text) for atom in atoms] == [
        ("heading", "Setting"),
        ("paragraph", "Earth is led by the World Federation"),
    ]


def test_geometry_atoms_prefer_ordered_content_text_over_split_inline_children():
    tree = {
        "tag": "p",
        "sourceTag": "p",
        "text": "Khan had a role in (1988), followed by",
        "contentText": "Khan had a role in Biwi Ho To Aisi (1988), followed by Maine Pyar Kiya.",
        "children": [
            {"tag": "a", "sourceTag": "a", "text": "Biwi Ho To Aisi", "children": []},
            {"tag": "a", "sourceTag": "a", "text": "Maine Pyar Kiya", "children": []},
        ],
    }

    assert geometry_atoms(tree) == [
        TextAtom(
            "paragraph",
            "Khan had a role in Biwi Ho To Aisi (1988), followed by Maine Pyar Kiya.",
            "root",
        )
    ]


def test_fidelity_report_applies_ninety_percent_recall_threshold():
    reference = [TextAtom("paragraph", "Alpha beta"), TextAtom("paragraph", "Gamma delta")]
    petite = [TextAtom("paragraph", "Alpha beta"), TextAtom("paragraph", "Gamma delta")]
    report = fidelity_report(reference, petite, threshold=0.9)
    assert report["content_recall"] == 1
    assert report["passed"] is True
