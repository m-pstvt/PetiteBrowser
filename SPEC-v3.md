# PetiteBrowser V3 Specification

Status: implementation basis (draft)

V3 is the next internal extraction architecture for PetiteBrowser. It keeps the existing V2 Markdown/API protocol while replacing subtree-first extraction with a browser-evidence graph and collection-first grouping.

The goal is a compact, stable reading layer for agents:

> The browser resolves layout, visibility, interaction, and repetition; the agent reasons about meaning.

V3 is not an HTML serializer, DOM dump, pixel renderer, or general computer-vision system.

## 1. Goals

V3 MUST:

- preserve the major content a human can perceive;
- preserve proximity and ownership (for example, a price stays with its product);
- keep grids, result lists, news lists, tables, and carousels together;
- tolerate heterogeneous collection members;
- expose useful offscreen/deferred members without exhaustive crawling;
- separate content from navigation, controls, overlays, and boilerplate;
- retain enough evidence to diagnose grouping mistakes;
- reduce tokens while preserving task success;
- remain usable by smaller models;
- keep current V2 handles and commands valid.

V3 SHOULD preserve semantic identity through ordinary DOM mutations, emit incremental updates, avoid repeating unchanged content, and prefer deterministic heuristics.

## 2. Non-goals

V3 does not attempt to:

- understand arbitrary Canvas, WebGL, or image-only applications;
- infer business logic or domain meaning perfectly;
- identify the JavaScript loop or framework component that created every node;
- explore every possible application state;
- replace an LLM's semantic reasoning;
- expose raw browser internals to normal agents;
- preserve exact pixels or typography;
- require an ML classifier for the initial implementation.

JavaScript provenance and paint/layer data MAY be diagnostic signals later, but MUST NOT be required for grouping.

## 3. Compatibility contract

V3 is an internal graph and projection upgrade, not a second public command language.

The current agent-facing commands remain authoritative:

| Handle/command | Meaning |
|---|---|
| **[lN]** | link/action target |
| **[tN]** | shortened or exact text |
| **[bN]** | control/disclosure |
| **[mN]** | media |
| **[nN]** | hidden navigation |
| **[qN]** | site-search form |
| **[xN]** | deferred collection/content |
| **[iN]** | collection item |
| **[fN]** | form |
| **scroll** | next viewport |
| **r ids / resolve** | resolve one or more handles |
| **s words / search** | full semantic-page search |
| **fm** | full Markdown diagnostic output |
| **fh** | full HTML diagnostic output |

The normal output MUST continue to use these handles. PPG IDs such as R12, G7, or I31 are internal and MUST NOT be presented as a replacement protocol.

Terminology mapping:

- Draft “inspect” means **resolve** for normal handle details.
- Draft “find” means **s words/search**.
- Draft “view item” means the existing **iN/items** operation.
- Draft “view deferred group” means **xN(all)** or **xN(start,count)**.
- Draft “open item” means follow the item's associated **[lN]**.
- DOM/layout/evidence inspection is diagnostic-only, not a normal agent command.

## 4. Processing pipeline

The implementation pipeline is:

~~~text
Browser session
  -> evidence capture
  -> Petite Page Graph (PPG)
  -> visibility/region analysis
  -> collection detection and deduplication
  -> text/link/media compression
  -> canonical Markdown projection
~~~

The PPG is the internal source of truth for one page epoch. Markdown is a projection of the graph, not the graph itself.

### Diagnostic map endpoint

For validation tools only, V3 exposes `GET /v3/pages/{page_id}/map`. The default `format=md` is a compact human-readable view of regions and collections. `format=json` returns the bounded PPG evidence graph, including node bounds, visibility, text evidence, component hints, parent/child relations, collection membership, and reading order. `viewport_only=true` and `max_nodes` bound the response. This endpoint is not part of the agent-facing command language.

## 5. Browser evidence layer

The browser backend MUST be behind an adapter. The semantic engine MUST NOT depend directly on CDP object shapes.

The adapter should provide, where available:

- composed DOM and shadow-DOM information;
- rendered text and text ranges;
- layout rectangles and document/viewport coordinates;
- computed styles needed for visibility and grouping;
- viewport and document dimensions;
- scroll positions;
- accessibility roles, names, and ignored state;
- links, URLs, forms, and controls;
- frames;
- mutation and navigation events;
- activity signals for stabilization;
- optional screenshots/OCR evidence.

The initial backend remains Chromium. Firefox, Chrome, and Edge MAY be added behind the same adapter for comparison or fallback; they are not required for V3 correctness.

### 5.1 Evidence versus conclusions

Raw evidence must remain traceable internally. Derived fields such as “product”, “news”, or “price” are heuristic conclusions and must not overwrite source evidence.

Use:

~~~text
source evidence + confidence + derived role
~~~

rather than only a final guessed role.

## 6. Petite Page Graph

The PPG is a multi-relational graph. It MUST NOT assume that DOM ancestry is semantic ancestry.

A node may have independent relationships for:

- DOM parent/children;
- composed/shadow parent;
- layout container and slot;
- accessibility parent;
- region/collection membership;
- visual proximity;
- interaction target;
- source frame.

Conceptual internal node:

~~~text
PPGNode {
  internal_id
  source: {frame, backend_node_id?, tag?, attributes?}
  text: {rendered?, raw?, normalized?}
  layout: {bounds?, document_bounds?, display?, position?, overflow?, opacity?}
  accessibility: {role?, name?, description?, ignored?}
  interaction: {href?, clickable?, focusable?, editable?, actions[]}
  visibility: {state, confidence}
  relations: {dom_parent?, layout_parent?, ax_parent?, region?, collection?}
  identity: {content_signature?, navigation_signature?}
  evidence: {sources[], scores[]}
}
~~~

Every node is not automatically relevant. Capture MUST be bounded by node, text, frame, and collection limits.

## 7. Visibility and coordinate model

Visibility is not boolean. Internal states are:

~~~text
VISIBLE
OFFSCREEN
CLIPPED
CSS_HIDDEN
AX_HIDDEN
OCCLUDED
INACTIVE
RENDERING_DEFERRED
DETACHED
UNKNOWN
~~~

The external representation normally collapses these into:

~~~text
visible content
below viewport
collapsed/deferred content
blocked by overlay
~~~

Raw visibility states are diagnostic-only.

The graph MUST retain document bounds, viewport bounds, overlay/top-layer membership, fixed/sticky status, and frame coordinate mapping. Fixed and sticky elements MUST NOT be grouped with ordinary document-flow elements solely because they are nearby.

## 8. Regions

Before projection, the graph SHOULD identify coarse regions:

~~~text
navigation
header
main
sidebar
footer
dialog/overlay
generic section
~~~

Region names are advisory. Correct boundaries and ownership matter more than perfect labels.

Existing V2 behavior MUST be preserved:

- top navigation is compact and repeated paths are deduplicated;
- mega menus and footer links are available on demand;
- cookie/newsletter overlays are handled as blocking controls;
- menus/filters do not dominate body content unless requested.

Each emitted node has one primary projection owner, even if the internal graph contains several relationships.

## 9. Semantic identity and epochs

Browser node IDs MUST NOT be exposed as stable semantic IDs.

The service creates session/page-scoped handles. IDs SHOULD survive ordinary hydration and React re-rendering when logical content is unchanged.

Identity evidence may combine normalized primary URL, prominent text, accessible name, image identity, collection position, DOM identity, content hash, and prior graph identity.

Rules:

- same page and compatible epoch: preserve handles where possible;
- new navigation/page boundary: invalidate page-local handles;
- scroll: keep page revision and existing handles valid;
- virtualized node reused for another item: assign a new item identity;
- major filter/navigation replacement: create a new revision/epoch.

Responses MUST continue to expose **[page:pN]** and **[revision:N]**. Stale-handle errors remain explicit.

## 10. Collection-first grouping

Collection detection is the main V3 grouping operation.

The algorithm MUST:

1. find candidate peer sets;
2. score whether they form one collection;
3. establish membership;
4. inspect member fields;
5. deduplicate clones/duplicates;
6. project the collection.

Exact subtree equality MUST NOT be required.

Signals, in descending importance:

- shared effective layout container;
- equivalent grid/flex/scroll slots;
- regular x/y alignment and spacing;
- similar outer geometry;
- common primary-link patterns;
- common image/prominent-text patterns;
- accessibility relationships;
- URL patterns;
- CSS classes and subtree similarity.

CSS classes and subtree similarity are supporting evidence only.

A collection SHOULD retain layout parent/type, member count, visible member count, slot geometry, primary-link pattern, deduplicated count, and confidence for diagnostics.

After membership is established, compare fields sparsely:

~~~text
common: title, link, image?, price?
optional: badges[], variants[], ratings[], actions[]
~~~

A member MUST remain in the collection when it lacks optional fields.

Nested collections are allowed internally, but the normal projection MUST avoid duplicating an item in unrelated buckets. Each emitted item has one primary output owner.

## 11. Carousels and virtualized collections

A carousel is one collection, not one collection per visible slide.

Signals include horizontal clipping/overflow, repeated slots, next/previous controls, slide indicators, changing membership, and inactive/translated members.

The graph must distinguish known members from currently visible members.

The projection should state:

~~~text
Featured items — carousel
16 known items
Items 1–3 currently visible
[next: bN] [previous: bN]
~~~

If members are not all mounted, bounded probing MAY use real clicks/scrolls. Discovery MUST stop at configured action, time, or item limits and MUST deduplicate previously observed members.

Do not probe destructive controls or submit forms during collection discovery.

## 12. Duplicate and responsive-copy handling

Candidate duplicate identity may use normalized primary URL, prominent text, primary image, accessible name, and content hash. Duplicate evidence is not sufficient by itself because legitimate products can share a title.

Responsive desktop/mobile copies with matching links/items and mutually exclusive visibility SHOULD become one logical collection. Carousel wraparound clones and hidden measurement copies SHOULD be removed from normal output.

## 13. Reading order and proximity

Reading order operates at region and collection level first, not by globally sorting every text box by y,x.

It should consider document flow, layout position, grid/flex order, CSS order, columns, RTL/writing mode, overlays, fixed/sticky boundaries, and semantic section boundaries.

Within an item, nearby title, price, rating, badge, image, and actions MUST remain associated even when DOM ancestry is fragmented.

## 14. Controls, actions, menus, and overlays

Content and interaction remain separate internally.

Native semantics, AXTree, browser clickability, and limited runtime probing may identify open, click, type, select, toggle, submit, expand, collapse, next, previous, and scroll.

Do not exhaustively reverse-engineer framework event listeners.

A blocking dialog or overlay receives projection priority. Underlying elements MUST NOT be presented as normally actionable while occluded.

Carousel buttons, disclosure buttons, tab controls, and other controls use existing **[bN]** handles. They are not a new inspect command.

## 15. Text, links, and media projection

V3 MUST inherit current V2 compression rules:

- merge adjacent text blocks when they are one reading-flow passage, up to the configured word limit;
- show short text in full and summarize long text;
- expose exact text via **[tN]**;
- keep prices, ratings, units, and labels adjacent to their owning item;
- deduplicate repeated links while preserving first useful position;
- shorten URLs to **[lN]**;
- preserve links that carry semantic meaning even when repeated;
- expose image/media details through **[mN]** lookup;
- expose a session glossary only when new aliases are introduced;
- keep media and links out of unrelated repeated-item buckets.

Unlabelled decorative images and zoom-modal links SHOULD be suppressed from normal output unless they carry useful context.

## 16. Search

Full-page search uses the semantic index, not only visible text nodes.

It MUST search, where available, rendered text, summarized and exact text, link labels and URLs, media alt/caption metadata, control labels, form labels/placeholders, deferred/below-viewport content, and collection fields.

Each match SHOULD return:

~~~text
handle
snippet
item/collection
up to three semantic parents
region
position/visibility
~~~

The normal agent command remains **s words/search**.

## 17. Scrolling and deferred content

Scrolling is a real browser action and may trigger lazy loading, IntersectionObserver, sticky transitions, and network requests.

The service MUST preserve existing page-local handles after scrolling, refresh only affected graph regions where possible, provide one clear below-viewport/deferred representation, support **xN(start,count)** and **xN(all)** for known deferred items, and stop exploration at configured limits.

A scroll response may contain only a page update when unchanged content does not need to be resent.

## 18. Stabilization and page epochs

There is no universal page-loaded signal.

A page epoch is established using a minimum wait, structural quiet window, important mutation threshold, and maximum wait. Network activity alone MUST NOT determine readiness. Low-value animation, clocks, rotating ads, and telemetry DOM noise should be ignored where possible.

After meaningful changes, increment the page revision and emit a compact update:

~~~text
PAGE UPDATE
results
+ 10 items
loading indicator removed
~~~

Unchanged navigation, filters, and earlier items should not be resent.

## 19. Frames, Shadow DOM, and generated content

Frames remain distinct internally. Same-origin and permitted cross-origin content may be processed when accessible.

The semantic engine SHOULD use composed/flattened presentation for common Shadow DOM components while retaining source-frame/root evidence internally.

Rendered pseudo-element text may be included when visible and meaningful. Ads and irrelevant embedded widgets must not dominate the representation.

## 20. Structured metadata and OCR

JSON-LD, schema.org, OpenGraph, microdata, and similar metadata may enrich a known visible item but MUST NOT override visible browser state.

OCR is an optional fallback for DOM-incomplete or image-heavy pages. It is not required for conventional DOM-rendered content and must remain bounded by time and confidence thresholds. OCR evidence should be mapped back to DOM/region geometry where possible.

## 21. Diagnostics

Normal agents receive compact Markdown. Diagnostics may expose richer evidence.

A future diagnostic operation may report collection members, layout parent/type, slot geometry, common link pattern, deduplicated nodes, hidden responsive duplicates, confidence, and evidence.

For an item it may report source nodes, bounds, visibility, primary URL, AX role/name, collection membership, and identity signature.

These diagnostics are separate from **resolve**. Normal agents should not need raw DOM/layout dumps.

## 22. Resource limits

The implementation MUST make limits configurable:

~~~text
max_nodes
max_text_words
max_frames
max_collection_members
max_active_probes
max_scroll_probes
max_discovery_time
max_snapshot_bytes
~~~

On reaching a limit, emit a compact deferred marker rather than failing the page.

## 23. Implementation milestones

### Milestone 1 — Evidence adapter and bounded PPG

- composed DOM evidence;
- layout bounds;
- AX evidence;
- visibility state;
- frame identity;
- bounded snapshots.

Deliverable: internal PPG with no advanced grouping.

### Milestone 2 — Projection compatibility

- preserve current handles and endpoints;
- regions and reading order;
- page boundaries/revisions;
- current text/link/media compression;
- menus, overlays, and deferred output.

Deliverable: V3 graph rendered through the existing V2 Markdown protocol.

### Milestone 3 — Collection detection

- grid/flex/scroll peer detection;
- spatial slots;
- collection confidence;
- heterogeneous members;
- primary ownership;
- nested collections.

Deliverable: generic repeated blocks that do not merge unrelated repeats.

### Milestone 4 — Deduplication and hidden members

- responsive copies;
- carousel clones;
- offscreen known members;
- content-visibility;
- repeated links and common-template suppression.

Deliverable: one logical collection with compact member output.

### Milestone 5 — Dynamic updates

- carousel probing;
- bounded collection scrolling;
- virtualized item identity;
- semantic stabilization;
- group-level diffs.

Deliverable: persistent collections across interaction.

### Milestone 6 — Diagnostics and optional engine comparison

- collection/item evidence diagnostics;
- OCR-to-DOM mapping where needed;
- Firefox/Chrome/Edge adapter experiments;
- no engine switch unless benchmarks justify it.

## 24. Acceptance criteria

V3 is acceptable when it can represent:

1. a product grid with optional variants as one collection;
2. a carousel with more known members than visible members;
3. responsive duplicate markup as one logical collection;
4. an article with coherent paragraphs, headings, tables, and sidebar separation;
5. a news page with section-level repeated article groups;
6. a virtualized or infinite list after bounded scrolling;
7. a modal that blocks its underlying page;
8. a page with Shadow DOM or iframes without losing useful content.

Measure collection precision/recall, item membership accuracy, reading-order correctness, link/price association, duplicate rate, hidden-member discovery, stable-ID persistence, interaction success, small-model task success, tokens, and latency.

End-to-end task success is the primary metric. A structurally elegant graph that lowers task completion is a regression.

## 25. Initial prototype boundary

The first V3 prototype MUST remain deliberately small:

1. open a page in Chromium;
2. capture bounded DOM, layout, and AX evidence;
3. build a PPG;
4. detect CSS Grid/Flex peer collections;
5. keep heterogeneous members together;
6. distinguish visible/offscreen/hidden members;
7. deduplicate obvious clones;
8. emit the existing compact Markdown format.

Do not begin with JavaScript provenance, browser forks, exhaustive exploration, domain-specific classifiers, or a new public command language.

The hypothesis to validate is:

> Collection-first grouping based on browser layout evidence produces better agent representations than subtree-first DOM bucketing while retaining the token-saving behavior of V2.


## 26. Final implementation clarifications

### 26.1 Response envelope and page boundaries

Every full page response MUST identify the session, page, and revision:

~~~text
[session:sN]
[page:pN]
[revision:N]
~~~

A response that starts a new page context MUST include one page boundary. Same-page fragments MAY omit a repeated page marker, but MCP clients must be able to recover the active page from the latest marker.

The canonical first response may include a compact legend only when new handle types or aliases are present. A page update MUST identify only changed regions and must not resend unchanged content.

### 26.2 Access and failure states

A browser response must distinguish a successfully rendered page from an access problem. The internal page state SHOULD include:

~~~text
READY
LOADING
CONSENT_REQUIRED
LOGIN_REQUIRED
CAPTCHA
BOT_BLOCKED
NETWORK_ERROR
UPSTREAM_ERROR
TIMEOUT
EMPTY_OR_UNCONFIRMED
~~~

Blocked, CAPTCHA, consent, login, and upstream failures MUST be reported explicitly. They MUST NOT be returned as a successful empty page.

### 26.3 Popups, new tabs, and navigation targets

A link or search action that opens a popup/new top-level tab SHOULD be adopted as the active page for the current agent session, unless the caller explicitly requests background-tab behavior.

The opener page, target page, and frame identity must remain distinguishable internally. A popup must not cause the agent to receive the old page while believing navigation succeeded.

### 26.4 Site-search actions

A site-search handle **[qN]** is a browser action, not merely a text field. After submitting it, the service MUST wait for meaningful structural/content change using the stabilization policy, then project the resulting page.

If no meaningful result change occurs, return an explicit search error rather than silently returning the original page. The search field may be offscreen or hidden in a menu; the action layer must restore/activate it when safely possible.

### 26.5 Tables and infoboxes

Tables and key-value infoboxes are first-class semantic structures.

The extractor MUST:

- identify header rows/columns separately from data rows;
- avoid emitting table headers as ordinary content rows;
- preserve key/value and column associations;
- keep links in cells when they carry meaning;
- project large tables as bounded rows with an **[xN]** deferred handle;
- preserve the table title and nearest section/region.

A Wikipedia-style infobox should project as labelled facts, not as an unstructured repeated list.

### 26.6 Compression defaults

Compression settings remain configurable, but the default policy inherits V2:

- short text is shown in full;
- long adjacent paragraphs are merged only when they follow the same reading flow;
- merged passages are capped by a configured word limit (currently approximately 150 words);
- long passages receive a compact preview and an exact **[tN]** range;
- exact-text requests are bounded and paginated;
- prices, ratings, dates, units, and labels are never summarized away from their owner.

### 26.7 Accessibility search

Full AXTree output remains diagnostic-only. Normal agents use semantic AX search:

~~~text
GET /v2/pages/{page}/axtree/search?query=...&limit=...
~~~

AX matches SHOULD include the role/name, handle when available, visibility, and up to three semantic parents.

### 26.8 Safety and origin boundaries

Read operations may be automatic. Form submission, purchases, account changes, message sending, and other externally consequential actions require explicit caller confirmation.

Navigation and site-search actions remain restricted to the active browser session and must preserve the requested origin policy where a task specifies one.

### 26.9 Existing diagnostic endpoints

The existing hierarchy, geometry, patterns, projection, source Markdown, source HTML, and screenshot endpoints remain diagnostic tools. They may consume the PPG internally but are not required in the compact agent response.



### 26.10 Session and transport semantics

Every follow-up request MUST carry **X-Session-Id**. Clients SHOULD use the latest **X-Page-Id** returned by the service; MCP may omit it when the server tracks the current page.

Sessions are isolated and expire according to the current service policy (currently five minutes). Links remain valid for the session where possible; page-local text, item, control, media, search, and deferred handles belong to the active page/epoch.

Normal agent responses use Markdown/text. JSON is reserved for transport metadata or diagnostics that explicitly require it.
