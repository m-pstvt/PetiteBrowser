"""Compact OCR-backed Markdown rendering shared by diagnostic and CLI tools."""

from __future__ import annotations

import re

from .atoms import markdown_blocks, ocr_visible_atoms
from .link_filter import navigation_target, ocr_matched_label
from .visibility import tokens


def _is_code_noise(text: str) -> bool:
    """Reject stylesheet and script blobs that can leak from rendered HTML."""
    return (
        ("{" in text and "}" in text and text.count(";") >= 2)
        or text.count("#ot-sdk-cookie-policy") >= 2
        or ("function(" in text and text.count(";") >= 2)
    )


def compact_page(
    markdown: str,
    ocr_text: str,
    links: list[dict[str, str]],
    *,
    page_url: str,
    link_ids: dict[str, str] | None = None,
    suppressed_link_ids: set[str] | None = None,
    controls: list[dict[str, str]] | None = None,
    chrome_sections: list[str] | None = None,
    primary_content_text: str | None = None,
    primary_blocks: list[dict[str, str]] | None = None,
) -> tuple[str, dict[str, str]]:
    """Render visible content and return the current page's short-ID registry."""
    dom_links_by_target = {
        navigation_target(link["href"]): (
            (link_ids or {}).get(navigation_target(link["href"]), f"l{index}"),
            link,
        )
        for index, link in enumerate(links, start=1)
    }
    suppressed_link_ids = suppressed_link_ids or set()
    primary_tokens = tokens(primary_content_text or "")

    def in_primary_region(text: str, *, minimum: int) -> bool:
        if not primary_tokens:
            return True
        text_tokens = tokens(text)
        if not text_tokens:
            return text.casefold() in (primary_content_text or "").casefold()
        matches = len(text_tokens & primary_tokens)
        return matches >= min(minimum, len(text_tokens)) and matches / max(1, len(text_tokens)) >= 0.5

    suppressed_labels = {
        re.sub(r"\s+", " ", link["label"]).strip().casefold()
        for link_id, link in dom_links_by_target.values()
        if link_id in suppressed_link_ids
    }
    compact_lines: list[str] = []
    seen_text: set[str] = set()
    emitted_link_ids: set[str] = set()

    def emit_atom(atom, *, full_text: bool = False) -> str | None:
        text = atom.text if full_text else re.sub(r"\b(\w+)(?:\s+\1\b)+", r"\1", atom.text, flags=re.IGNORECASE)
        minimum = 1 if atom.kind in {"heading", "link"} else 2
        if (_is_code_noise(text) or text.casefold() in suppressed_labels
                or not in_primary_region(text, minimum=minimum)):
            return None
        if atom.kind == "heading":
            return "#" * (atom.heading_level or 2) + " " + text
        if atom.kind == "link" and atom.href:
            dom_link = dom_links_by_target.get(navigation_target(atom.href, base_url=page_url))
            if not dom_link:
                return None
            link_id, link = dom_link
            if link_id in suppressed_link_ids:
                return None
            emitted_link_ids.add(link_id)
            return f"{text} [{link_id}]"
        return text if atom.kind == "text" else None

    blocks = markdown_blocks(markdown)
    has_product_envelope = any(block.kind == "heading" and block.heading_level == 1 for block in blocks)
    if has_product_envelope:
        visible_tokens = tokens(ocr_text)
        retain_envelope = False
        for block in blocks:
            if block.kind == "heading" and block.heading_level == 1:
                retain_envelope = bool(tokens(block.text) & visible_tokens) and in_primary_region(block.text, minimum=1)
            if not retain_envelope:
                continue
            def atom_visible(atom) -> bool:
                atom_tokens = tokens(atom.text)
                if not atom_tokens:
                    return atom.text.casefold() in ocr_text.casefold()
                matched = len(atom_tokens & visible_tokens)
                minimum = 1 if atom.kind in {"heading", "link"} else 2
                return matched >= minimum and matched / len(atom_tokens) >= 0.45

            visible_atoms = [atom for atom in block.atoms if atom_visible(atom)]
            if not visible_atoms or not any(in_primary_region(atom.text, minimum=1) for atom in visible_atoms):
                continue
            rendered = [
                item for atom in visible_atoms
                if (item := emit_atom(atom, full_text=True))
            ]
            if rendered:
                # Ratings are commonly a one-token text node immediately before
                # a review link; preserve that relationship in the output.
                if len(rendered) == 2 and rendered[0].isdigit() and "review" in rendered[1].casefold():
                    compact_lines.append(rendered[0] + " · " + rendered[1])
                else:
                    compact_lines.append(" ".join(rendered))
    else:
        for atom in ocr_visible_atoms(markdown, ocr_text):
            if line := emit_atom(atom):
                compact_lines.append(line)

    # CAI can omit visible product facts such as a price. Primary DOM blocks
    # are only a fallback and still require OCR evidence.
    for block in primary_blocks or []:
        label = block["text"]
        if not in_primary_region(label, minimum=1):
            continue
        if text := ocr_matched_label(label, ocr_text):
            level = 2 if block.get("tag", "").startswith("h") else 3
            line = "#" * level + " " + text
            if not any(text.casefold() in existing.casefold() for existing in compact_lines):
                compact_lines.append(line)

    # Crawl4AI may omit a card's anchor or give it a different label from the
    # rendered DOM. DOM geometry establishes that it is in the viewport; OCR
    # independently verifies its label before it is added to the output.
    for link_id, link in dom_links_by_target.values():
        if link_id in emitted_link_ids or link_id in suppressed_link_ids:
            continue
        if not in_primary_region(link["label"], minimum=1):
            continue
        if text := ocr_matched_label(link["label"], ocr_text):
            emitted_link_ids.add(link_id)
            compact_lines.append(f"{text} [{link_id}]")

    compact_lines = [
        line for line in compact_lines
        if not (line.casefold() in seen_text or seen_text.add(line.casefold()))
    ]
    registry = {link_id: link["href"] for link_id, link in dom_links_by_target.values()}
    actions = [
        (link_id, link["label"])
        for link_id, link in dom_links_by_target.values()
        if link_id not in emitted_link_ids and link_id not in suppressed_link_ids
    ]
    compact = "\n\n".join(compact_lines).strip()
    if actions:
        compact += ("\n\n" if compact else "") + "## Actions\n"
        compact += "\n".join(f"- {label} [{link_id}]" for link_id, label in actions)
    for section in dict.fromkeys(chrome_sections or []):
        title = "Main menu" if section == "m1" else "Footer"
        compact += ("\n\n" if compact else "") + f"## {title} [{section}]"
    tabs = [control for control in controls or [] if control.get("kind") == "tab"]
    disclosures = [control for control in controls or [] if control.get("kind") != "tab"]
    if tabs:
        compact += ("\n\n" if compact else "") + "## Product options\n"
        compact += "\n".join(f"- {control['label']} [{control['id']}]" for control in tabs)
    if disclosures:
        compact += ("\n\n" if compact else "") + "## Collapsed sections\n"
        compact += "\n".join(f"- {control['label']} [{control['id']}]" for control in disclosures)
    return compact + "\n", registry
