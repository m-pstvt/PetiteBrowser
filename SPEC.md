# LLM Browser Layer — Product and API Specification

**Status:** draft 0.1
**Purpose:** provide an API-oriented browser layer that gives an LLM the useful, actionable parts of a web page while avoiding token-heavy markup, hidden UI, repeated navigation, and long URLs.

## 1. Problem

Crawl4AI (CAI) produces useful Markdown but can still include content a user cannot presently see: expanded language pickers, hidden accordions, repeated menus, cookie UI, footer material, and verbose link destinations. This wastes an LLM's context and makes actions less reliable.

The browser layer will:

- retrieve a page through CAI;
- identify content visible in the rendered viewport using screenshots plus OCR;
- return compact, structured page summaries by default;
- expose links and form controls through short, session-scoped identifiers;
- let a client progressively request a section, follow a link, fill a form, or submit it.

The service is an orchestration and interpretation layer; it is not a new browser engine.

## 2. Goals and non-goals

### Goals

- Reduce tokens without hiding content likely to satisfy the user's task.
- Preserve visible, actionable links and form controls.
- Give each page interaction stable short IDs such as `l1`, `s3`, `f2`, and `b1`.
- Support multi-step browsing within a session that expires after five minutes of inactivity.
- Make any state-changing action explicit and auditable.
- Degrade safely to CAI Markdown when screenshot/OCR extraction is unavailable.

### Non-goals for the first release

- Perfect visual/semantic reconstruction of every website.
- Authentication, CAPTCHAs, payment, file upload, or bypassing access controls.
- Persisting browsing histories after a session expires.
- Treating OCR alone as the source of truth for URL targets or form selectors.

## 3. Source services and current assumptions

| Service | Endpoint | Confirmed capability | Role |
| --- | --- | --- | --- |
| Playwright for Python | in-process | persistent isolated browser context, DOM, screenshots, accessibility tree, clicks and form actions | authoritative browser and interaction layer |
| Crawl4AI Python library | in-process | converts `raw:<html>` input into Markdown | post-interaction HTML-to-Markdown conversion |
| Local worker | `http://192.168.1.135:8765/ocr` | multipart screenshot OCR; `engine` and `psm` options | visible-text detection |
| Existing CAI HTTP wrappers | `:8800/api/crawl` and `:8765/crawl4ai` | accept only `http`/`https`; raw HTML is rejected | optional baseline/comparison adapters only |

Architecture decision: Playwright owns page state and all interactions. After consent handling or any other interaction, Petit Browser passes `page.content()` to the in-process Crawl4AI library as `raw:<html>` to generate Markdown. The installed HTTP wrappers are not used for this conversion because both reject the `raw:` scheme; their JavaScript hooks also do not provide a verifiable, persistent action result.

## 4. Core design

### 4.1 Session

A `session_id` represents a single browser context. It contains:

- current URL, page revision, viewport settings, cookies/browser state where available;
- a registry mapping short IDs to canonical URLs, DOM selectors, and element metadata;
- page outline and cached extracted sections;
- `last_activity_at`.

Sessions expire five minutes after their last successful API call. Expiry deletes the registry and browser state. Any request for an expired session returns `410 SESSION_EXPIRED`; the caller starts a new session.

Link IDs are scoped to a session and are never reused while that session is active. Following `l7` creates a new page revision and assigns fresh IDs to its visible links, while `l7` remains followable for the rest of the session. An API response must always include both `session_id` and `page_id`.

### 4.2 Two evidence sources

CAI Markdown is the semantic source: headings, prose, link targets, labels, and form structure. Rendered screenshots plus OCR are the visibility source: what is actually on screen.

The extraction pipeline must associate OCR text with CAI/DOM elements by normalized text, geometry where available, and surrounding heading context. It must not delete content merely because OCR missed it. Instead, classification has three outcomes:

- `visible`: shown in the viewport and eligible for the default response;
- `hidden_or_collapsed`: present in CAI/DOM but not currently visible; excluded from default output, retained for an explicit request;
- `uncertain`: retained when confidence is low, especially headings, forms, error messages, and task-relevant text.

### 4.3 Viewport sampling

Take a screenshot at the initial viewport and a second screenshot after a deterministic one-viewport scroll ("page down"). Compare OCR token sets and element positions.

This is useful evidence but is not sufficient to identify menus by itself: a sticky article heading, a chat widget, and a persistent navigation bar can all appear in both images. Classify chrome using a combination of:

- presence across sampled viewports;
- location near a viewport edge;
- semantic/DOM role (`nav`, `header`, `footer`, `menu`, `dialog`);
- link density and repetition;
- content position in CAI/DOM.

Do not automatically remove primary navigation. Summarise it as a compact navigational section, because it frequently contains the only route to the requested content.

### 4.4 Output modes

`mode: "outline"` is the default. It returns page title, a small number of sections, actionable controls, and short IDs—not the entire page.

`mode: "focused"` returns the requested section or element, paginated and bounded by a response token/character budget.

`mode: "full"` returns cleaned Markdown only when explicitly requested. It remains structured and uses short IDs rather than raw URLs.

## 5. Progressive disclosure recommendation

Yes—outline-first progressive disclosure is the recommended default. It is most effective for long pages, catalogues, documentation, and sites whose expanded menus inflate CAI output. It should not be the only mode: very short pages and direct fact-finding requests are cheaper as a single focused result.

The outline must include enough text for the model to choose correctly: section title, one short summary or count, and the important action IDs. Returning only arbitrary headings such as `Products` is too lossy. Use semantic, user-visible sections rather than raw HTML section nodes.

Example first response:

```json
{
  "session_id": "s_7j2k",
  "page_id": "p_1",
  "url": "https://shop.example/products",
  "title": "Products | Example Shop",
  "sections": [
    {"id": "s1", "kind": "navigation", "label": "Main menu", "items": ["Home", "Products", "Support"]},
    {"id": "s2", "kind": "content", "label": "Products", "summary": "48 products; filters for category and price.", "range": "1-5 of 48"},
    {"id": "s3", "kind": "content", "label": "Help and policies", "summary": "Shipping, returns, and contact information."}
  ],
  "actions": [
    {"id": "l1", "kind": "link", "label": "Products", "section_id": "s1"},
    {"id": "f1", "kind": "form", "label": "Product filters", "section_id": "s2"}
  ]
}
```

`GET /v1/pages/{page_id}/sections/s2?offset=0&limit=5` can then return:

```json
{
  "items": [
    {"id": "l2", "label": "Product 1", "summary": "Short visible description and price."},
    {"id": "l3", "label": "Product 2", "summary": "Short visible description and price."}
  ],
  "range": "1-5 of 48",
  "next_offset": 5
}
```

## 6. Public API (v1)

All endpoints use JSON and require `X-Session-Id` after session creation.

| Method and path | Purpose |
| --- | --- |
| `POST /v1/sessions` | Create a session and open the supplied URL. |
| `GET /v1/pages/{page_id}` | Return a page in `outline`, `focused`, or `full` mode. |
| `GET /v1/pages/{page_id}/sections/{section_id}` | Fetch an identified section; supports `offset` and `limit`. |
| `POST /v1/pages/{page_id}/links/{link_id}/follow` | Navigate using a registered short link ID. |
| `POST /v1/pages/{page_id}/controls/{control_id}/expand` | Expand a visible accordion/disclosure in the retained browser context. |
| `GET /v1/pages/{page_id}/forms/{form_id}` | Describe the visible fields and submit controls of a form. |
| `PATCH /v1/pages/{page_id}/forms/{form_id}` | Set one or more draft field values; does not submit. |
| `POST /v1/pages/{page_id}/forms/{form_id}/submit` | Submit the draft after explicit caller intent. |
| `DELETE /v1/sessions/{session_id}` | End a session early. |

### 6.1 Create session

`POST /v1/sessions`

```json
{"url":"https://example.com/products","mode":"outline","viewport":{"width":1440,"height":1800}}
```

Responses include the session/page identifiers, outline, `expires_at`, and warnings. Supported optional controls: `max_chars`, `language`, and `include_navigation` (default `true`).

### 6.2 Follow link

`POST /v1/pages/p_1/links/l2/follow`

The service resolves `l2` from the session registry. It never accepts a raw destination URL at this endpoint. The response is a new page outline and page ID.

### 6.3 Expand a disclosure

`POST /v1/pages/p_1/controls/b1/expand`

The service clicks the rendered control in the retained Playwright context, then returns a new page revision. Collapsed sticky navigation and footer links are represented as `m1` and `f1` rather than repeated actions.

### 6.4 Form schema and interaction

`GET /v1/pages/p_1/forms/f1`

```json
{
  "id":"f1",
  "label":"Search products",
  "method":"GET",
  "fields":[
    {"id":"i1","label":"Search","type":"text","required":false,"value":"","options":[]},
    {"id":"i2","label":"Category","type":"select","required":false,"options":[{"id":"o1","label":"All"},{"id":"o2","label":"Books"}]}
  ],
  "submit_actions":[{"id":"b1","label":"Search","effect":"navigates"}]
}
```

`PATCH` accepts `{"values":{"i1":"socks","i2":"o1"}}`. Values are held as a draft in the session. `submit` accepts `{"submit_action_id":"b1"}`.

For a `POST`, a delete action, a purchase flow, or any operation detected as potentially irreversible, the response must first be `409 CONFIRMATION_REQUIRED` with a concise, redacted preview of the destination/effect. A second call with `{"submit_action_id":"b1","confirm":true}` performs it. GET search forms may submit directly.

## 7. Data and ID rules

- IDs are opaque, sequential-looking but unguessable in production (for example `l_01H...`); compact aliases such as `l1` are response-local conveniences.
- Every registry record stores type, accessible label, canonical target/selector, page revision, and visibility confidence.
- Raw URLs are omitted from normal payloads. Include an optional `canonical_url` only when the caller requests `include_urls=true` and policy permits it.
- Never expose passwords, credit-card values, authentication tokens, or hidden inputs in form output.
- Preserve meaningful link text; do not substitute an ID for the human-readable label.

## 8. Extraction pipeline

1. Validate URL against SSRF policy; create an isolated Playwright browser context and session.
2. Navigate with Playwright and wait for the page's initial stable state.
3. Detect a visible cookie/consent dialog; click only a clear consent action such as “Accept all cookies”, then verify the dialog is hidden or detached before proceeding.
4. Capture the initial viewport screenshot through Playwright and OCR it using `POST /ocr` (default engine `rapidocr`, PSM 6 initially).
5. Scroll one viewport with Playwright, capture a second screenshot, and OCR it.
6. Obtain the post-interaction rendered DOM with `page.content()` plus DOM bounding boxes, accessibility roles, links, and form-control metadata.
7. Pass the rendered HTML as `raw:<html>` to the in-process Crawl4AI library to produce baseline Markdown.
8. Build an element model from the DOM/Crawl4AI output; reconcile it with OCR and visibility signals.
9. Identify boilerplate/navigation/footer/hidden-expansion candidates; score confidence rather than applying brittle deletion rules.
10. Produce the semantic outline, register links/sections/forms, and return the requested mode.
11. On follow, field update, or submit, retain the same Playwright context, increment page revision, and repeat as needed.

Fallback: if OCR is unavailable or fails, return Crawl4AI Markdown derived from the same post-interaction DOM with DOM-based boilerplate heuristics and set `warnings: ["visibility_detection_unavailable"]`. Never claim content is visible when it was not verified.

## 9. Errors, limits, and security

Use structured errors: `{ "error": { "code", "message", "retryable", "details" } }`.

Required error codes include `SESSION_EXPIRED` (410), `PAGE_NOT_CURRENT` (409), `UNKNOWN_ELEMENT_ID` (404), `ELEMENT_NOT_VISIBLE` (409), `CONFIRMATION_REQUIRED` (409), `UNSUPPORTED_CONTROL` (422), `UPSTREAM_TIMEOUT` (504), and `UPSTREAM_UNAVAILABLE` (503).

Security requirements:

- block private, loopback, link-local, and cloud-metadata destinations unless an explicit allowlist permits them; revalidate after redirects and DNS resolution;
- enforce URL, response-size, redirect, page-load, OCR-image-size, and per-session action limits;
- isolate browser contexts by session and clear them on expiry;
- redact sensitive query parameters and field values in logs;
- define an authentication/tenant boundary before exposing the service outside a trusted network.

## 10. Success metrics and acceptance tests

Compare baseline CAI Markdown with the browser layer on a representative set of docs, ecommerce, news, forms, SPA, and menu-heavy sites.

| Metric | Initial target |
| --- | --- |
| Default-response token reduction | >= 50% median versus CAI Markdown |
| Visible primary content retained | >= 95% human-audited recall |
| Visible actionable links retained | >= 98% recall |
| Hidden/collapsed menu options in default output | <= 5% of candidates |
| Successful short-ID link resolution | >= 99% |
| Form field/control identification | >= 90% on supported forms |
| Session expiry | registry inaccessible within 5 minutes plus cleanup grace period |

Acceptance scenarios:

1. A language selector with 100 hidden options appears as one compact control, not 100 Markdown links.
2. A sticky main menu is compactly exposed and remains followable.
3. A product list returns a count and first page; remaining products are obtained by section pagination.
4. A search form can be inspected, filled, and submitted, returning a new page revision.
5. A destructive or transactional submit requires confirmation and redacts sensitive values.
6. OCR failure returns a usable fallback with an explicit warning.
7. IDs from a previous page revision and expired sessions are rejected.

## 11. Open decisions and spike plan

Before implementation, run a short technical spike against 10–20 representative URLs to validate:

- Playwright context persistence across navigation, consent handling, and ordinary supported forms;
- consent-dialog detection and verification, including a safe no-action result for ambiguous banners;
- in-process Crawl4AI `raw:<html>` conversion quality and latency using `page.content()` from the post-interaction DOM;
- OCR accuracy and latency on Playwright viewport screenshots, including non-English text;
- whether DOM bounding boxes and accessibility roles improve OCR-to-element matching;
- the best default response budget and outline granularity; measure task completion, not token reduction alone.

The spike should compare Playwright-DOM/Crawl4AI Markdown, the same Markdown with OCR filtering, and outline-first progressive disclosure. The recommended default is the variant with the best task-success-per-token ratio, with a `full` escape hatch for ambiguous pages.

## 12. Delivery order

1. Install Playwright and Crawl4AI Python dependencies; build a browser-context manager and raw-HTML-to-Markdown adapter.
2. Implement verified cookie-consent handling, screenshot capture, and the spike harness; capture baseline corpus and metrics.
3. Add `POST /sessions` outline output with link shortening and an in-memory five-minute expiry registry.
4. Add section discovery/pagination, visibility scoring, stateful navigation, and supported GET forms.
5. Add POST form confirmation, observability, hardening, and evaluation gates.
