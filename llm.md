# Using Petite Browser

Petite Browser returns only OCR-verified, primary-page content and assigns short IDs to actions. Keep the session and page IDs from every response; page IDs change after navigation or tab selection.

## Start a session

`POST /v1/sessions` with `{"url":"https://example.com"}`. Send `Accept: text/markdown` for compact Markdown, or `Accept: application/json` for metadata. Read the `X-Session-Id` and `X-Page-Id` response headers.

## Act on IDs

- `lN` is a followable link: `POST /v1/pages/{page_id}/links/{lN}/follow`.
- `tN` is a product/range tab: `POST /v1/pages/{page_id}/controls/{tN}/select`.
- `bN` is a collapsed disclosure. Prefer querying its text directly with `POST /v1/pages/{page_id}/sections` and `{"ids":["bN"]}`. This returns only the requested section's DOM Markdown and leaves the page collapsed.
- `m1` and `f1` are collapsed main-menu/footer markers, not actions.

Send `X-Session-Id` on every request after session creation. Do not invent IDs or send raw URLs to a follow endpoint.

## Working efficiently

Start with the compact page. Follow `lN` only when a destination is needed, select `tN` to switch a product variant/range, and query only the `bN` sections relevant to the task. The session expires after five minutes of inactivity.
