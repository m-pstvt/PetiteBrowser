# Extraction Quality Roadmap

## Goal

Petite Browser should expose enough faithful evidence for an LLM to complete
every feasible WebBench task while avoiding the page chrome that consumes most
tokens. The immediate target is WebBench READ tasks. CREATE, UPDATE, DELETE,
authentication, and file-manipulation tasks additionally require the planned
V3 interaction layer.

The extraction objective is deliberately asymmetric:

- Missing evidence is a correctness failure.
- A small amount of extra boilerplate is only a token cost.
- Therefore, retain evidence internally and suppress it only in projections.

## V2 product boundary

V2 is a lean reading layer with basic navigation. It is not a textual copy of
the accessibility tree and it does not expose every available interaction.
V3 will add forms, filters, sorting, and richer control operation.

The V2 design invariants are:

1. Preserve what the user would read: complete wording, inline order, block
   order, containment, and visual vicinity.
2. Preserve relationships rather than decoration. Price must remain with its
   product and a label with its value; font weight and visual highlighting do
   not need separate tokens.
3. A visible menu trigger is content, but a hover/click submenu is deferred.
   Initially emit the visible label and a compact element handle. A separate
   lookup or navigation call can reveal its destinations or activate it.
4. Deduplicate navigation targets without deleting their visible anchor text.
   The first useful occurrence registers the short link handle; later mentions
   remain readable text and reuse the existing registry entry when queried.
5. Deduplicate by action identity, not merely spelling. Preserve distinct URL
   fragments, form actions, and same-page controls when they behave differently.
6. Hidden, below-viewport, and secondary content remains addressable without
   occupying the initial reading projection.
7. Optimise for the broadly reusable 20 percent of structures that cover most
   reading tasks: prose, headings, facts, lists, cards, tables, disclosures,
   links, and visible navigation labels. Site-specific exceptions must be
   justified by a more general structural signal.

Global ordering is less important to an LLM than local ownership. The pipeline
may compact or reorder independent page regions, but it must not separate or
reorder content inside a semantic unit.

## Core pipeline

Keep these stages separate so each can be tested independently:

1. Render and stabilize the live page with Playwright.
2. Build a lossless evidence tree from rendered DOM, accessibility, geometry,
   structured data, controls, frames, and open shadow roots.
3. Annotate regions with content, chrome, repetition, visibility, and ownership
   signals without deleting nodes.
4. Build semantic units: paragraphs, headings, facts, tables, lists, cards,
   disclosures, media, and controls.
5. Rank units for the generic viewport projection or a task-focused query.
6. Serialize selected units to compact Markdown with resolvable handles.

## Current failure points

### Text fidelity

- Direct text is collected before descendant text, which can move inline links
  and entities out of sentence order.
- Visual sorting is useful for block siblings but can corrupt inline reading
  order.
- Paragraph previews can omit the predicate, subject, unit, or label needed to
  interpret a fact.
- Flattening descendant values can separate labels from their values.

### Content coverage

- Selecting the first `main`, `[role=main]`, or `article` can choose one card
  rather than the complete page content.
- Hard ignored selectors permanently remove potentially relevant sidebars,
  references, forms, headers, and footers.
- The DOM visitation budget counts nodes that will never become evidence and
  can truncate later content silently.
- `DOMContentLoaded` can be earlier than meaningful client-rendered content.
- Cross-origin frames and shadow-root content are not represented fully.

### Boilerplate suppression

- Landmark and class-name rules are useful signals but unsafe deletion rules.
- A region can be both chrome for one task and evidence for another—for example
  a footer containing contact details.
- Repeated site chrome is not yet learned across pages in the same session.

## Milestone 1: lossless text fidelity

Create an ordered content event stream for every semantic block:

```text
block_start(p)
text("Earth is governed by the ")
link_start(l4)
text("World Federation")
link_end(l4)
text(", under the leadership of ")
link_start(l5)
text("Brazilians")
link_end(l5)
text(".")
block_end(p)
```

Derive both plain text and compact Markdown from this stream. Preserve link
offsets and the complete normalized block text. Use DOM order inside inline
content and rendered geometry only to order block-level siblings.

Additional work:

- Find and score all candidate content roots; retain multiple disjoint roots.
- Count emitted evidence nodes rather than every visited DOM node.
- Make truncation explicit and retrievable.
- Add fixtures for inline links, emphasis, citations, nested spans, generated
  text, tables, definition lists, and visually reordered grids.

Acceptance criteria:

- Normalized paragraph text exactly matches rendered `innerText`.
- Removing handle syntax from projected prose recovers the original sentence.
- Inline links remain attached to their original anchor text and position.
- No source content is silently lost because of a node budget.

## Milestone 2: non-destructive boilerplate scoring

Replace binary ignored selectors with annotations and a weighted score.

Positive signals:

- `main` or `article` ownership
- sentence and punctuation density
- heading followed by prose or facts
- table, definition, or label/value structure
- large central visual region
- unique text and task-query overlap

Negative signals:

- navigation, banner, complementary, or content-info landmark
- high link density or control density
- fixed or sticky positioning
- repeated short labels
- peripheral geometry
- class/id tokens such as navigation, promotion, sharing, or advertising
- structural fingerprint repeated across pages in a session

Classify regions as `primary`, `secondary`, `chrome`, or `irrelevant`.
Classification changes the initial projection only. Every retained region has a
handle or another retrieval path.

On the first page, use landmark, density, repetition, and geometry priors. On
later pages, compare normalized text, link targets, and subtree shape to learn
stable site chrome. Emit unchanged chrome once, then use a compact marker.

Acceptance criteria:

- Contact/footer questions remain answerable.
- Navigation remains available without dominating ordinary page output.
- Repeated headers and footers shrink after the first page in a session.
- Uncertain regions are deferred rather than destroyed.

## Milestone 3: structural facts

Represent factual relationships explicitly:

- HTML tables and ARIA grids
- `dl`/`dt`/`dd`
- adjacent label/value `div` pairs
- product specifications
- price, former price, delivery charge, and total
- rating value and review count
- dates, availability, and variants

Use rendered proximity, shared parentage, alignment, typography, and semantic
attributes to infer ownership. JSON-LD, microdata, and Open Graph data may
confirm or supplement rendered facts, but must retain provenance and must not
silently override conflicting visible values.

## Milestone 4: task-focused recall

Add a focus endpoint over the complete stored evidence tree:

```text
GET /v2/pages/{page_id}/focus?query=Earth leadership government
```

Start with inexpensive retrieval:

- exact phrase and token matches
- stemming and BM25-style ranking
- heading and label proximity boosts
- content-region and visibility boosts
- boilerplate and repetition penalties
- neighboring sentence/context windows

Return complete evidence sentences or fact groups, never only a five-word
preview. Generic browsing remains viewport-first; focus retrieval is driven by
the agent's current task.

## Milestone 5: rendering coverage

- Wait for meaningful DOM/text/geometry stability after navigation and actions,
  bounded by a short timeout.
- Traverse open shadow roots.
- Represent accessible cross-origin frames through Playwright frame APIs.
- Detect lazy content and expose a scroll/continue action rather than silently
  representing all below-viewport content as `[BV]`.
- Record blocked, timed-out, and truncated regions explicitly.

## What Crawl4AI and html2text teach us

### html2text

html2text is primarily a faithful serializer, not a main-content detector. Its
streaming parser processes start tags, text data, and end tags in source order
while maintaining state for links, lists, blockquotes, headings, tables,
emphasis, code, whitespace, and line breaks. This is why inline prose generally
survives intact: formatting decisions wrap an ordered text stream instead of
reconstructing sentences from descendant labels afterward.

What to borrow:

- ordered event-stream serialization
- explicit state for nested inline formatting and anchors
- deterministic whitespace and block-boundary handling
- configurable handling for links, images, tables, and code
- a broad raw Markdown representation before relevance filtering

What it does not solve:

- browser rendering and visibility
- visual ownership and proximity
- boilerplate identification
- repeated product/card structure
- task relevance

### Crawl4AI

Crawl4AI separates raw Markdown from optional `fit_markdown`. Its default
generator uses a modified html2text implementation for faithful conversion,
then optionally applies a content filter and converts the retained HTML again.
It also deduplicates URLs into reference-style citations.

Its pruning filter scores subtrees using text density, inverse link density,
tag weights, class/id hints, and text length. Its BM25 filter builds ordered
text chunks, ranks them against a user query or page metadata, boosts semantic
tags such as headings and table headers, and restores selected chunks to
document order.

What to borrow:

- raw/lossless output and filtered output as separate products
- text density and inverse link density as soft signals
- query-aware BM25 ranking with semantic-tag boosts
- preservation of document order after ranking
- URL deduplication and short reference handles

What not to copy directly:

- decomposing low-scoring nodes, because it makes false negatives unrecoverable
- blanket deletion of `nav`, `footer`, `header`, `aside`, `form`, or `iframe`
- class-name regexes as final decisions
- word-count thresholds that can erase short but decisive facts
- BeautifulSoup-only structure after rendering, because it loses live geometry,
  visibility, control state, and interaction ownership

Petite Browser should therefore use html2text's fidelity principle and
Crawl4AI's two-stage filtering principle, while retaining Playwright geometry,
session memory, progressive disclosure, and resolvable evidence handles.

## Evaluation loop

Maintain a case file containing URL, task, expected facts, expected navigation,
and page category only for reporting—not for choosing extraction rules. Record:

- evidence recall before LLM inference
- answer correctness
- token use and number of retrieval calls
- latency
- content omitted or reordered
- structure or ownership lost
- navigation/action failure
- agent failure to retrieve available evidence
- answer-synthesis failure

Fix extraction only when the evidence tree or projection is responsible. Do not
add a site-specific heuristic to compensate for an agent reasoning failure.

### Crawl4AI differential coverage tests

Use Crawl4AI raw Markdown as an independent coverage oracle for the same
rendered DOM snapshot. Do not compare against `fit_markdown`, because its
pruning filter can remove valid evidence, and do not use whole-document edit
distance, because menu suppression and Markdown formatting would dominate the
score.

Test procedure:

1. Capture one post-interaction Playwright HTML snapshot.
2. Feed that exact snapshot to both Petite extraction and Crawl4AI conversion;
   neither side may navigate independently.
3. Convert Crawl4AI raw Markdown into semantic reference atoms: headings,
   paragraphs, list items, table rows, and link labels.
4. Normalize both sets by decoding entities, folding whitespace, removing
   Markdown syntax, separating URLs from anchor text, and case-folding for
   comparison while retaining the originals for diagnostics.
5. For every reference content atom, find the best compatible Petite atom using
   normalized Levenshtein similarity. Match like kinds where possible and do
   not allow one Petite atom to satisfy unrelated reference atoms repeatedly.
6. Require at least `0.90` similarity for an atom to count as faithfully
   recovered. Report unmatched and partially matched atoms verbatim.

Primary metric:

```text
content_recall = matched reference content atoms / reference content atoms
```

The initial target is at least 90 percent content recall per page and across the
fixture corpus. Weight factual tables, paragraphs, headings, and card content
more heavily than navigation or footer atoms, but always publish both weighted
and unweighted results.

Track separate metrics so a high recall score cannot conceal an unusable map:

- `boilerplate_precision`: proportion of initially emitted atoms that are
  useful content rather than chrome
- `text_fidelity`: mean and minimum similarity of matched atoms
- `reading_order`: preservation of relative order for matched sibling blocks
- `ownership`: whether facts, prices, links, and controls remain under the same
  semantic parent
- `link_fidelity`: anchor-label and resolved-target agreement
- `deferred_recall`: content omitted initially but available through a valid
  handle or focus query

Crawl4AI is a differential oracle, not ground truth. A mismatch is acceptable
when Petite intentionally suppresses boilerplate, combines adjacent paragraphs,
or represents a structure more accurately. Keep an explicit allowlist of such
reviewed differences with a reason; never lower the global threshold silently.
