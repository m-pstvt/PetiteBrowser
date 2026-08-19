# Petite Browser V2

Markdown-first, read-only web access. Indentation shows ownership. Labels such as `section`, `block`, `menu`, `options`, and `item` describe layout; they are not actions.

## Handles

`[lN]` link · `[tN;w:N]` text · `[bN]` disclosure · `[mN]` media · `[nN]` hidden navigation · `[qN]` site search · `[xN]` deferred items · `[iN]` item · `[fN]` form · `[scroll]` next viewport. Use AX search for semantic labels; full AXTree is diagnostic-only. Never invent IDs. A bare repeated `[lN]` keeps its earlier label/URL. Replace any `~N` phrase alias using the response glossary; aliases stay stable in the session.

Keep `X-Session-Id` on every request and use the latest `X-Page-Id`. `[page:pN]` marks a page boundary; same-page fragments may omit it. Links last for the session; other IDs belong to the current page. Scrolling keeps the page revision and old IDs valid. Sessions expire after five minutes.

## Start

```http
POST /v2/sessions
{"url":"https://example.com"}
Accept: text/markdown
```

## Actions

Follow: `POST /v2/pages/{page}/links/lN/follow`

Expand: `POST /v2/pages/{page}/controls/bN/expand`

Read exact text (up to 100 words per call): `GET /v2/pages/{page}/text/tN?start_word=0&word_count=100`

Get item details (1–20): `POST /v2/pages/{page}/items` with `{"ids":["iN"]}`

Resolve several IDs (1–20): `POST /v2/pages/{page}/resolve` with `{"ids":["lN","tN","mN","xN(0,5)"]}`. Use `xN`, `xN(start,count)`, or `xN(all)` for deferred items; use `scroll` alone for the next viewport.

Open hidden navigation: `GET /v2/pages/{page}/navigation/nN`

Search the full page model (text, links, media, controls, forms, below-viewport content): `GET /v2/pages/{page}/search?query=word`

Run site search: `POST /v2/pages/{page}/search/qN` with `{"query":"..."}`

Media details: `GET /v2/pages/{page}/media/mN`

Forms: `GET /v2/pages/{page}/forms/fN`; submit only when the task requires it.

Diagnostics: `/v2/pages/{page}/source?format=md` or `format=html`.
AX search: `GET /v2/pages/{page}/axtree/search?query=word&limit=20`; returns compact semantic matches and parents, not the full tree.

## Strategy

Read the first map. Follow only relevant links. Prefer nearby text and card fields. Use `tN` for exact prose, `iN` for product/card details, `search` for buried facts, `resolve` to batch lookups, and `xN`/`scroll` for deferred content. Do not infer unlabeled prices, ratings, fees, or URLs. Ignore menus and filters unless needed.
