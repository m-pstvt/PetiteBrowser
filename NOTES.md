# Browser-layer spike notes

## Current direction

The default browser response must be small Markdown, not a large JSON payload.
Use Crawl4AI for semantic text, Playwright for authoritative browser state and
actions, and OCR as the visibility allowlist.

## What works

- Session-scoped Playwright contexts and compact Markdown responses.
- OCR inspection endpoint and command-line tools.
- Consent handling with a Playwright click for explicit cookie actions.
- Crawl4AI Markdown inspection, OCR spike artifacts, and Markdown AST parsing.
- AST parsing splits inline links from their parent list/card item and drops image atoms.
- The spike currently uses viewport 1 only, strips URLs/images, and reduces the BBC sample by roughly 90%.
- Self-links and repeated DOM link targets are removed before short IDs are assigned.

## Known limitations

- `tools/run_spike.py` still reconciles link atoms to DOM links by exact label. This drops product links when OCR clips their labels; Amazon showed this.
- Plain-text matching is exact normalized token overlap. It needs local Levenshtein alignment to tolerate OCR mistakes and locate the visible span.
- The compact spike has only basic chrome/navigation handling; it needs a DOM role/geometry pass to separate navigation, main content, and footer.
- The direct spike artifacts are diagnostic only and should remain ignored under `tmp/`.

## Next implementation step

For every initial-viewport-visible DOM link, fuzzy-match its full accessible label against OCR windows using local Levenshtein alignment. Emit only the matched substring followed by its short ID; retain the full canonical href only in the session registry. Resolve the DOM link by canonical target where needed, not by exact displayed label.

Example:

```text
DOM label: AGARO Relaxo Electric Handheld Full Body Massager with 8 Massage Heads, 5 Mode & 6 Speed Settings...
OCR:       AGARO Relaxo Electric Handheld Full Body Massager with 8 Massage Heads, 5 Mode & 6...
Output:    AGARO Relaxo Electric Handheld Full Body Massager with 8 Massage Heads, 5 Mode & 6… [l40]
```
