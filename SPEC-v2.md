# LLM Browser Layer — Product and API Specification v2

**Status:** draft

## 1. Purpose

Return the smallest useful representation of a rendered web page to an LLM.
The default response contains only content currently viewable in a `1440 × 1800`
viewport, plus compact handles for content the LLM may request later.

The design priorities, in order, are:

1. **Proximity:** facts that belong together stay together. A product's price,
   description, availability, and action must appear in the same item.
2. **Clear demarcation:** preserve meaningful page, section, list, and item
   boundaries so an LLM can tell what a fact applies to.
3. **Briefness:** omit, summarize, or defer anything not needed to select the
   next action.

Visual ordering and heading styling are not requirements. The LLM needs
relationships and labels, not a reproduction of the human layout.

## 2. Findings from v1

Keep:

- Short, session-scoped URL/action IDs. They substantially reduce tokens and
  make navigation a simple ID-based operation.
- Menu detection and compact menu output. Expanded or repeated menu entries
  must not dominate a page response.
- Direct access to accordion/disclosure contents. LLMs navigate these handles
  easily when the label and child count are exposed.

Change:

- Do not run OCR in the normal extraction path. Its observed latency (up to
  eight seconds per page) is too expensive for the value it adds.
- Do not emit a whole page, all media metadata, or expanded hidden UI by
  default.
- Do not flatten lists into unrelated text. Retain each item's local context.

## 3. Source of truth and visibility

Playwright owns browser state, interaction, and visibility decisions. The
service creates a session with a default viewport of `1440 × 1800`, navigates,
waits for the initial stable state, and inspects the rendered DOM.

An element is **visible** only if all of the following hold:

- Playwright reports it visible (`locator.is_visible()`);
- it has a non-empty bounding box;
- its bounding box intersects the viewport rectangle; and
- it is not inside a collapsed, hidden, or inert ancestor.

For an actionable element, use a Playwright `trial=True` click (where
applicable) before advertising it as directly actionable. A failed trial click
means the action is not offered as visible; it may still be represented by an
expandable or unavailable handle with a reason.

Only the initial viewport is returned by default. Content below it is retained
in the page model as deferred content, not discarded. This keeps initial
responses bounded. Emit at most one
`## Below viewport [BV]` section containing a short outline of meaningful
offscreen sections with `xN` handles; never suffix every offscreen node with
`[BV]`. The stored offscreen body remains searchable and resolvable without
being included initially. Also offer one `[scroll]` continuation for pages
whose lazy or virtualized content requires a real viewport advance.

### 3.1 Transient overlays

Keep the existing verified cookie/consent-banner handling. Extend the same
safe pattern to visible newsletter popups and other non-essential promotional
modals: identify the dialog, choose only an unambiguous dismiss/close action
(such as `Close`, `No thanks`, or a labelled close button), perform it, and
verify that the dialog is hidden or detached before extraction.

Do not enter an email address, opt in, subscribe, accept marketing, or make any
other promotional choice on the user's behalf. If no unambiguous dismiss action
exists, retain the overlay as a compact dialog/control atom and continue only
when the underlying page is otherwise accessible.

OCR is optional diagnostic tooling only. It must not block a response, decide
visibility, or be required for normal operation.

## 4. Page model

The page model is a compact tree of semantic atoms. Atoms preserve parent-child
relationships and local proximity. Within each parent, serialize siblings in
approximate rendered reading order (top to bottom, then left to right), rather
than blindly trusting DOM order. Exact pixel ordering is not an API contract.

| Atom | Meaning | Default representation |
| --- | --- | --- |
| `page` | Page title and top-level groups | title plus groups |
| `section` | A coherent content region | label, brief text, children/handle |
| `repeating_block` | A repeated card/grid/row pattern | shared schema, count, and item instances |
| `list` | Related repeated content | count plus visible items |
| `item` | One list/card/result/product | its own fields and actions together |
| `text` | Short prose | inline text or a text handle |
| `control` | Link, button, input, disclosure | short ID and label |
| `media` | Image, video, document, or other asset | useful local alt preview plus a short media tag |

### 4.1 Proximity rules

- Detect repeated DOM siblings and visually repeated cards/rows as a
  `repeating_block` before extracting individual items. Typical examples are
  product grids, search-result cards, hotel rows, article feeds, and comparison
  tables.
- A repeating block exposes the fields common to its items as a compact
  `schema` (for example `title`, `price`, `rating`, `availability`, and
  `actions`) and emits each visible occurrence as an `item` instance. The
  schema is descriptive, not a requirement that every item has every field.
- Group elements only when they have a substantially shared DOM pattern and
  nearby repeated geometry. Do not merge visually adjacent but semantically
  different cards. A block may contain nested repeating blocks where the DOM
  establishes that relationship.
- Use the rendered subtree shape together with stable CSS classes, ARIA roles,
  and `data-*` attribute names as a component fingerprint. Ignore transient
  state classes such as `active`, `loading`, and carousel position modifiers.
  Preserve component ancestry when uninformative wrapper elements are removed.
- A parent may contain several distinct sibling repeat families. Bucket and
  emit each local run independently (for example, a horizontal category strip
  followed by an artwork grid); detecting one family must not replace or
  flatten the parent's other children.
- Prefer the deepest stable semantic item over a repeated layout wrapper. When
  repeated rows each contain several similarly structured children with mostly
  distinct destination links, flatten the rows and expose those linked cards
  as the repeating items. Grid rows and carousel tracks are layout, not items.
- Do not treat repeated inline anchors inside prose, headings, or table cells
  as cards or link strips. Preserve the containing sentence as text. Likewise,
  same-document table-of-contents fragments are content structure rather than
  global navigation routes.
- A large independently linked rendered leaf may represent a visual card when
  image wrappers were removed during geometry simplification. Use its rendered
  size to distinguish it from an inline link, and retain one destination handle
  per card.
- Preserve meaningful descendant links inside fact-table cells next to their
  labels. Do not emit unlabelled image/file targets as fact links.
- Extract repeated cards as `item` atoms before extracting their descendants.
  Associate price, rating, availability, description, and actions with the
  nearest containing item.
- Never collect prices, links, or descriptions into page-wide independent
  lists when a containing item can be identified.
- A section handle returns that section's content; an item handle returns that
  item's content. Handles must not return unrelated sibling content.
- For lists, include the count and enough visible items to identify the right
  one. Each returned item keeps its own label, summary, price-like values, and
  actions together.
- Select at most one primary repeating block: the strongest product grid,
  search results, news feed, or equivalent central collection. For up to 100
  available items, retain every title/headline and primary link even below the
  viewport. Keep full nearby fields only for its visible items. Other repeating
  blocks remain bounded normally so reviews, recommendations, and chrome do not
  dominate the response.

### 4.2 Demarcation rules

Use DOM structure, ARIA roles, labels, repeated geometry, and accessible names
to identify groups. Headings are useful evidence but are not mandatory.

- Menus, navigation, footers, dialogs, forms, and main content are separate
  groups.
- Every list has explicit `kind: "list"`, `label` when available, and `count`
  when known.
- Every item has a stable short ID and belongs to one parent list or section.
- Accordion/disclosure content is a child of its control, never merged into
  surrounding prose.

## 5. Progressive disclosure

Deferred content is represented by a short `expand` handle. It may denote:

- content below the initial viewport;
- content collapsed in the human UI;
- a long paragraph;
- remaining list items; or
- media metadata.

If the human page collapses content, the LLM response must also collapse it.
The LLM expands it through the service; it does not receive hidden content as
part of the initial payload.

### 5.1 Long text

Keep prose below 20 words inline. For prose of 20 words or more, return the
first five words and a text expansion handle with the full word count. This
avoids spending a tool call to recover a passage that was already cheap to
serve.

```md
Our flexible cancellation policy applies… [t1;w:84]
```

`t1` accepts `start_word` and `word_count`, allowing an LLM to request a
specific excerpt rather than the entire paragraph.

### 5.2 Lists

Apply the same separation used for accordion content to every list. The initial
response includes visible items only. Remaining or offscreen items have a list
handle with a count and support pagination.

Use `repeating_block` rather than a generic `list` whenever items share a card,
grid, row, or table-record pattern. The block's label identifies the collection
and its schema makes the repeated structure explicit to the LLM. This lets a
caller reason about "each product" without treating every field as unrelated
page text. Treat the block as a template diff: values shared by every child are
removed from the individual items and useful facts are emitted once as
`Shared: ...`. Pure template language such as `From` and carousel position
counters are omitted. Values that vary remain attached to their item. A price
shared by every item is retained once under `Shared`, rather than discarded.

After projection, a page-wide phrase pass may replace prose repeated at least
four times across otherwise unrelated blocks. Definitions appear once as
`[phrases: ~1=Save up to]`, and later `~1` occurrences expand to that phrase.
Use a conservative model-independent estimate of one token per phrase word,
two tokens per `~N` reference, and the per-entry glossary overhead. Emit
an index only when the estimated response size decreases. Never index prices,
numbers, dates, measurements, handles, or phrases shorter than three words.

```md
## Search results [block:g1; items:48; fields:title,price,rating,availability,actions]

- Shared: Free delivery
- Trail shoes · £90 [l4]

[x1;items:48]
```

### 5.3 Media

An image with useful author-supplied alt text appears at its inferred visual
position as `alt preview [m1]`; the media handle already identifies its type,
so no `Image:` prefix is emitted. If the image is an action, its local `[lN]`
follows the media handle. Long alt text is shortened in the initial response;
resolving `mN` returns its full alt text, source URL, dimensions, and media type.

Empty, generic (`image`, `photo`, `logo`, `loading`), or filename-only alt text
is omitted. Do not infer a description from surrounding prose or image pixels
in V2. If useful alt text merely repeats its card title or nearby caption, keep
omit the image locally. If image alt text adds information but its destination
link was already emitted with nearby text, retain the alt and `[mN]` but do not
repeat `[lN]`. Unlabelled assets may be exposed by a future optional asset-list
endpoint, but do not burden the default reading response.

## 6. API

Every endpoint response, including form and session lifecycle responses, uses
`Content-Type: text/markdown`. Responses use compact, readable Markdown and
short bracketed handles; they do not use JSON envelopes. IDs are opaque. Link
IDs are stable for the session; page content, control, text, and media IDs are
scoped to a page revision.
Normal responses omit raw URLs; link targets are followed through their short
IDs. Request bodies may remain JSON where field values or confirmation data are
submitted.

| Method and path | Purpose |
| --- | --- |
| `POST /v2/sessions` | Open a URL and return its compact viewport page. |
| `GET /v2/pages/{page_id}` | Re-read the current page in compact form. |
| `GET /v2/pages/{page_id}/source?format=md|html` | Return an unsuppressed rendered-page diagnostic. |
| `GET /v2/pages/{page_id}/navigation/{navigation_id}` | Expand a deferred header or mega-menu tree. |
| `GET /v2/pages/{page_id}/expand/{handle_id}` | Fetch deferred section, item, disclosure, or list content. |
| `GET /v2/pages/{page_id}/text/{text_id}` | Fetch a word-range from deferred text. |
| `GET /v2/pages/{page_id}/search` | Search the complete stored page model, including offscreen text and metadata. |
| `POST /v2/pages/{page_id}/resolve` | Resolve text/link/media/control handles, `xN` deferred content, or one `scroll` action. |
| `POST /v2/pages/{page_id}/search/{search_id}` | Submit a query through a displayed site-search control and return a new revision. |
| `GET /v2/pages/{page_id}/media/{media_id}` | Fetch one media asset's metadata. |
| `POST /v2/pages/{page_id}/links/{link_id}/follow` | Follow a registered visible link. |
| `POST /v2/pages/{page_id}/controls/{control_id}/expand` | Expand a rendered disclosure, then return a new revision. |
| `GET /v2/pages/{page_id}/forms/{form_id}` | Describe a visible form. |
| `PATCH /v2/pages/{page_id}/forms/{form_id}` | Set draft values without submitting. |
| `POST /v2/pages/{page_id}/forms/{form_id}/submit` | Submit a draft; confirmation rules apply. |
| `DELETE /v2/sessions/{session_id}` | Close a session. |

### 6.1 Create session

`POST /v2/sessions`

The request may use JSON (for example, `{"url":"https://shop.example/products",
"viewport":{"width":1440,"height":1800}}`); the response is Markdown.

The default response has this shape:

```md
# Products

[session:s1] [page:p1] [revision:1] [expires:2026-08-01T12:05:00Z]

Routes: TV [l1] · Film [l2] · Business [l3]
More navigation [n1]

## Products [block:g1; items:48; fields:title,price,actions]

- Trail shoes — £90 [item:i1] [link:l1 View]

[x2;items:48]

---
Media: [m1] [m2] [m3]
```

The heading nesting and item bullets communicate the semantic tree. Consumers
use handles and containment, not the position of sibling blocks, to interpret
it.

### 6.2 Resolve deferred content

`POST /v2/pages/p1/resolve` with `{"ids":["x2(1,10)"]}`

Returns only the requested object's direct content in Markdown. Its opening
line carries its compact handle and range. `x2` returns the next default slice,
`x2(index,count)` uses a zero-based absolute item index, and `x2(all)` returns
all stored items. It must preserve item-local fields and actions. Resolve
`{"ids":["scroll"]}` alone to advance one live viewport. Scroll-only movement
keeps the current page revision and preserves all handles already returned for
that page, while returning only the newly visible semantic band.
The legacy paginated `GET /expand/{handle_id}` remains available.

### 6.3 Read long text

`GET /v2/pages/p1/text/t1?start_word=20&word_count=40`

Returns the requested bounded word range as prose followed by a compact range
footer, for example `[t1;w:20-59/84]`. Invalid ranges are clamped to
the text bounds. The default maximum is 100 words.

### 6.4 Contextual search

`GET /v2/pages/p1/search?q=time_base` searches the complete stored page
model. A result returns the matching atom, its structurally associated context
(for example `dt+dd`, a table row, containing paragraph, list item, or card),
and up to three meaningful parents. Parent lines use the same compact atomic
representation and `lN`/`tN`/`bN` handles as the normal projection.
Anonymous layout wrappers are skipped.

Short labels and code identifiers must not be returned without explanatory
context when a definition, row, paragraph, or adjacent description can be
associated. Duplicate atoms resolving to the same contextual block are merged.

### 6.5 Media details

`GET /v2/pages/p1/media/m1`

Returns a compact Markdown definition list for the media tag: type, alt text,
source, dimensions, and parent handle, subject to normal redaction policy.
`source` is the only media detail that may contain a raw URL.

### 6.6 Diagnostic source

`GET /v2/pages/p1/source?format=md` returns visible rendered body text plus
complete link and image inventories from the current Playwright snapshot. It
also reports URL, document readiness, element count, and rendered text length.
It does not use the compact projection or Crawl4AI, so it remains useful when
the normal response is unexpectedly empty.

`format=html` returns Playwright's complete post-JavaScript DOM snapshot with
`Content-Type: text/html`. Both formats are intentionally unbounded diagnostic
artifacts and must not be used as normal LLM reading responses.

## 7. Extraction pipeline

1. Validate the URL, create an isolated persistent Playwright context, and
   navigate.
2. Handle an unambiguous visible consent banner or non-essential newsletter
   popup, if applicable, and verify the dialog is hidden or detached. Never
   submit an email address or opt in to marketing.
3. Read DOM, accessibility, computed visibility, viewport bounding boxes, and
   actionability trial results.
4. Mark visible, below-viewport, collapsed, hidden, and uncertain elements.
5. Remove or compact boilerplate: menus, repeated navigation, footers, cookie
   controls, and repeated page chrome. Retain each as an explicitly labelled
   group/handle when it may be useful. Emit a compact set of visible top routes
   and defer hidden mega-menu descendants behind one navigation handle. Do not
   repeat equivalent footer paths.
6. Build the semantic atom tree, detecting sections, repeating blocks, lists,
   items, actions, long text, and media. Attach descendants to their nearest
   meaningful parent.
7. Register compact IDs and serialize only the viewport-visible compact tree as
   Markdown. Reuse canonical URL IDs for the whole session. After a link first
   appears as `Label [lN]`, later meaningful occurrences may use bare `[lN]` to
   preserve positional context without repeating the label.
8. On navigation or expansion, increment the page revision and rebuild the
   affected model from the retained browser context.

Crawl4AI Markdown remains an optional semantic aid and fallback for difficult
DOMs. It must be reconciled with the DOM model and cannot cause hidden content
to appear in the default response.

## 8. Interaction and safety

Sessions expire after five minutes of inactivity. ID lookup after expiry returns
`410 SESSION_EXPIRED`. A stale page ID or a page-scoped handle from another
revision returns `409 PAGE_NOT_CURRENT`; a registered link ID remains followable
and resolvable until the session ends.

Errors also use compact Markdown, beginning with a machine-readable handle such
as `[error:SESSION_EXPIRED; retryable:false]`, followed by one concise
explanation and any safe next-action handle. Required codes include
`UNKNOWN_ELEMENT_ID`, `ELEMENT_NOT_VISIBLE`, `UNAVAILABLE_ACTION`,
`PAGE_NOT_CURRENT`, `SESSION_EXPIRED`, and `CONFIRMATION_REQUIRED`.

Form submissions that are POST, destructive, transactional, or otherwise
irreversible require a second call with `confirm: true`. Logs and normal
payloads redact credentials, payment data, tokens, hidden inputs, and sensitive
query parameters.

## 9. Acceptance criteria

1. Initial `1440 × 1800` responses contain no content solely below the
   viewport, except a compact expansion handle.
2. A product card returns its price and actions with that product, never with a
   different product or in a detached price list.
3. A collapsed human accordion is absent from normal content and retrievable by
   its labelled handle.
4. An unambiguous newsletter-popup close action is verified before extraction;
   the service never enters an email address or opts in to marketing.
5. A long paragraph initially uses a five-word preview, word count, and text
   handle; the caller can fetch any bounded word range.
6. A long list has a labelled count, visible item atoms, and paginated deferred
   items.
7. A product grid or repeated result row is represented as one
   `repeating_block` with an explicit shared schema and item-local values;
   visually adjacent non-matching cards are not merged into it.
8. Menus and repeated chrome are compacted without preventing navigation: top
   routes remain visible, the larger tree is available through `nN`, and paths
   repeated by mobile/sticky headers or footers are not re-labelled.
9. Media metadata and verbose alt text are absent from the initial response and
   available through tagged media lookups.
10. Normal page extraction has no OCR dependency or OCR wait.
11. Every endpoint response, including errors and form/session lifecycle
   responses, is compact Markdown rather than a JSON envelope.
12. Default output reduces tokens while retaining all visible actionable,
   trial-clickable controls and their accessible labels.

## 10. Delivery order

1. Replace OCR-based visibility filtering with Playwright visibility, bounding
   boxes, viewport intersection, and trial-click checks.
2. Implement the atom tree, repeated-card/grid detection, and
   proximity-preserving list/item extraction.
3. Add generic deferred handles, word-range text retrieval, and list pagination.
4. Add compact media tags and media lookup.
5. Update the interactive client and tests; measure task completion and
   response-token reduction on the existing representative corpus.
