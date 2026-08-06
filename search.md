# Site Search — V2 Implementation Specification

**Status:** proposed

## 1. Goal

Let an LLM search the current website with one compact action while preserving
the existing Playwright session and normal V2 extraction pipeline.

Site search is different from `GET /v2/pages/{page_id}/search`, which only
searches Petite Browser's stored page model. The two operations must remain
unambiguous.

Priorities:

1. Cover the common native and JavaScript search patterns generically.
2. Require one tool call after the search handle is discovered.
3. Avoid exposing ordinary form machinery or autocomplete noise.
4. Never guess a search URL when the rendered page provides an interaction.

## 2. User-facing representation

Expose only high-confidence site-search controls in the normal page response:

```md
Search products [q1]
```

Usually expose one search handle. At most three may be exposed when the page
clearly offers distinct scopes, such as `Search documentation [q1]` and
`Search support [q2]`.

`qN` is scoped to the current page revision. A successful search creates a new
revision and returns the normal canonical V2 Markdown for the results page.

Do not include field names, form methods, selectors, or submit-button handles
in the initial response.

## 3. API

```http
POST /v2/pages/{page_id}/search/{search_id}
Content-Type: application/json
X-Session-Id: {session_id}

{"query":"Fulton coffee table"}
```

The request body may be JSON because it contains caller-provided data. The
response remains `text/markdown` and carries the updated session, page, and
revision headers.

Validation:

- `query` must contain 1–300 non-whitespace characters.
- Reject unknown or stale `qN` handles.
- Do not combine site search with `/resolve`; it requires an argument and
  changes browser state.
- A query is navigation/read activity and does not require confirmation, even
  when a website internally submits it with POST.

Console syntax in `tools/browse.py`:

```text
q1 Fulton coffee table
```

The existing exact input `q` continues to close the session.

## 4. Search-box patterns

The detector should cover these patterns in order.

### 4.1 Native search form

```html
<form action="/search" method="get" role="search">
  <input type="search" name="q">
  <button type="submit">Search</button>
</form>
```

This is the highest-confidence and simplest case.

### 4.2 Text input in a search context

The field may use `type="text"`, but its surrounding form, accessible label,
name, placeholder, or submit button identifies it as search.

### 4.3 JavaScript-controlled input

React and other SPA implementations may have no form or action URL. A
controlled input reacts to Enter, a nearby button, or a JavaScript event and
updates either the URL or rendered results.

### 4.4 Collapsed header search

A labelled button may reveal a drawer, dialog, or expandable region containing
the actual searchbox. Associate an opener only when it controls or contains a
high-confidence search field. Do not treat an ordinary `/search` navigation
link as an input handle.

Autocomplete providers such as Algolia are still ordinary rendered inputs for
this milestone. Suggestions are ignored; submit the complete query directly.

## 5. Detection

Add `BrowserSession.search_controls()` returning browser-internal records:

```python
{
    "label": "Search products",
    "field_selector": "[data-petite-browser-search-field=...]",
    "submit_selector": "[data-petite-browser-search-submit=...]",
    "opener_selector": "[data-petite-browser-search-opener=...]",
    "form_selector": "[data-petite-browser-search-form=...]",
    "submit_mode": "button" | "enter" | "form",
    "confidence": 0.94,
}
```

Selectors are private implementation details and must never be serialized.
Attach temporary `data-petite-browser-*` attributes as the existing form code
does so selectors remain stable during the page revision.

### 5.1 Candidate selectors

Start with:

```css
input[type="search"]
[role="searchbox"]
form[role="search"] input:not([type="hidden"])
input[name]
input[aria-label]
input[placeholder]
```

Also inspect search openers matching buttons with accessible names such as
`Search`, `Open search`, or `Search site`, particularly when they have
`aria-controls`, `aria-expanded`, or `aria-haspopup`.

### 5.2 Confidence signals

Use a score rather than a single selector. Suggested weights:

| Signal | Score |
| --- | ---: |
| `input[type=search]` | +0.45 |
| `role=searchbox` | +0.45 |
| ancestor `form[role=search]` or `[role=search]` | +0.35 |
| form action path contains `search`, `find`, or `query` | +0.25 |
| label/placeholder contains `search` or `find` | +0.25 |
| name is `q`, `query`, `search`, `term`, or `keyword` | +0.20 |
| associated button is labelled Search | +0.20 |
| input is a password, email, telephone, date, or numeric field | reject |
| inside login, newsletter, checkout, filter, or comment context | −0.50 |

Clamp the score to `0..1` and expose candidates at `>=0.65`. Prefer the
highest-scoring candidate when multiple candidates share a form, controlled
region, or overlapping geometry.

Names and labels are case-insensitive and whitespace-normalized. Do not use
CSS class names alone as sufficient evidence; generated classes are noisy.

### 5.3 Visibility

- Visible search fields are preferred.
- A hidden field may be registered only when a visible, unambiguous opener
  controls its region.
- Below-viewport search fields are not useful when an equivalent header search
  exists.
- Search inside navigation/header chrome is intentionally retained even though
  normal content extraction suppresses that chrome.
- Ignore fields inside third-party iframes for the first milestone.

## 6. Execution

Add `BrowserSession.execute_search(control, query)`.

1. Re-locate the registered field and fail if it no longer exists.
2. If needed, trial-click and then click the registered opener.
3. Wait briefly for the controlled search field to become visible.
4. Fill the field using Playwright `locator.fill(query)` so framework input
   events are emitted.
5. Submit using the strongest available mechanism:
   - click the associated enabled submit button;
   - otherwise press Enter on the field;
   - otherwise request native form submission through the associated form.
6. Wait for one of these success signals:
   - main-frame navigation or URL change;
   - the main content subtree changes materially;
   - a results/list region appears;
   - the search field remains populated and a loading state completes.
7. Dismiss only the already-supported transient overlays.
8. Increment the revision, rebuild the page model, and return canonical V2
   Markdown.

Do not wait exclusively for `networkidle`; analytics, streaming, and polling
can keep the network busy indefinitely. Use a bounded race between navigation,
URL change, and DOM mutation, followed by the existing short stabilization.

The new page URL must come from `browser.page.url`, not the pre-search page
record. This matters for GET forms and client-side routing.

## 7. Service model

Add to `V2Page`:

```python
searches: dict[str, dict[str, Any]]
```

During `_render`:

1. Ask the browser for detected search controls.
2. Assign page-scoped IDs `q1`, `q2`, and `q3` in descending confidence.
3. Store the private interaction record in `V2Page.searches`.
4. Emit the compact search line after `Routes:` and before primary content.

Add to `V2SessionService`:

```python
async def site_search(session_id, page_id, search_id, query) -> tuple[V2Session, str]
```

The method validates the current revision, executes the interaction, advances
the revision, renders the browser's resulting URL, and returns the normal
projection.

## 8. Failure behaviour

Return concise stable errors:

| Condition | HTTP | Error |
| --- | ---: | --- |
| Session expired | 410 | `[error:SESSION_EXPIRED]` |
| Stale page ID | 409 | `[error:PAGE_NOT_CURRENT]` |
| Unknown search handle | 404 | `[error:UNKNOWN_ELEMENT_ID]` |
| Invalid query | 422 | `[error:INVALID_SEARCH_QUERY]` |
| Field/opener disappeared | 409 | `[error:SEARCH_UNAVAILABLE]` |
| No navigation or meaningful result change | 502 | `[error:SEARCH_NO_RESULT_CHANGE]` |
| Search interaction timed out | 504 | `[error:SEARCH_TIMEOUT]` |

A failed search must not increment the page revision. If the UI was opened or
the query filled before failure, either restore the previous state when safe or
re-render the unchanged revision so the stored handles match the live DOM.

Zero results is a successful search when the site visibly reports that no
results were found.

## 9. Security and interaction boundaries

- Search is treated as read-only navigation.
- Never submit credentials, emails, personal data, uploads, or payment fields.
- Never choose autocomplete suggestions in the first version.
- Reject candidates inside login, registration, subscription, checkout, or
  comment forms even if their placeholder contains the word “search”.
- Do not construct or call an undocumented backend/search API directly.
- Keep queries in browser memory and normal request logs only; do not add a new
  persistence layer.

## 10. Implementation milestones

### Milestone 1 — Native and visible search

- Detect visible native forms, `type=search`, `role=searchbox`, and strongly
  labelled text inputs.
- Add `qN` storage, canonical output, API route, and console command.
- Support associated submit buttons and Enter.
- Re-render the resulting URL as a new revision.

Expected coverage: conventional ecommerce, news, government, documentation,
and CMS search forms.

### Milestone 2 — JavaScript and collapsed search

- Detect standalone controlled inputs.
- Associate safe header openers with hidden search fields.
- Detect SPA result changes without requiring navigation.
- Add bounded mutation/navigation waiting and recovery after failure.

### Milestone 3 — Quality hardening

- Rank multiple site-search scopes.
- Deduplicate desktop/mobile copies of the same search control.
- Test autocomplete overlays without serializing their suggestion noise.
- Add fixtures for shadow DOM and iframe cases before deciding whether their
  coverage justifies the complexity.

## 11. Tests

### Unit and fixture cases

1. Native GET form with `input[type=search]` and submit button.
2. `role=searchbox` using Enter with no form.
3. Text input inferred from label, name, action, and nearby button.
4. Hidden input associated with a labelled `aria-controls` opener.
5. Duplicate desktop/mobile forms collapse to one exposed handle.
6. Newsletter email and login inputs are rejected.
7. Product filter text input is not mistaken for site search.
8. Multiple distinct scopes retain meaningful labels.
9. Invalid and stale handles do not mutate the revision.
10. Zero-results page is returned as a successful new revision.
11. SPA results update is recognized without a URL change.
12. Search links and result-card hierarchy survive normal V2 projection.

### Live smoke set

Use a small rotating set representing different implementations:

- Wikipedia or another native GET search;
- a major ecommerce search;
- a React/SPA search;
- a site with a collapsed header search;
- a site with autocomplete.

Live tests are diagnostic and should not make the deterministic test suite
depend on external availability.

## 12. Acceptance criteria

Milestone 1 is complete when:

- high-confidence site search appears as one compact `[qN]` handle;
- an agent can submit a query in one call;
- native and JavaScript Enter-based fixture searches return a new V2 revision;
- the results are processed by the existing hierarchy, repetition, shortening,
  link, and deferred-content pipeline;
- failed searches leave the session usable;
- no login, newsletter, checkout, filter, or ordinary text form is exposed as
  site search; and
- the full test suite passes without adding site-specific extraction rules.

## 13. Deliberate non-goals

- Search-engine API discovery or direct backend requests.
- Autocomplete suggestion selection.
- Advanced search/filter forms.
- Voice, image, barcode, or file-based search.
- Cross-origin iframe search.
- Site-specific selectors in production code.
- Instructions in `llm.md` for individual websites.
