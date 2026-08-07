# Using Petite Browser V2

Petite Browser is a Markdown-first, read-only browser for LLMs. It returns a
compact map of rendered primary content, then lets you retrieve only the
content or metadata needed for the task.

Keep the `X-Session-Id` and `X-Page-Id` headers from every response. A page ID
changes after following a link or expanding a control. Send `X-Session-Id` on
all subsequent requests.

## Start

Create a session with:

```text
POST /v2/sessions
{"url":"https://example.com"}
```

Send `Accept: text/markdown`. The response is Markdown, not JSON. It starts
with a compact legend and may contain these scoped opaque handles:

- `[lN]` — followable link.
- `[tN;w:N]` — deferred text with total word count.
- `[bN]` — expandable disclosure, such as product details.
- `[mN]` — media asset.
- `[nN]` — deferred navigation tree (for example, a hidden mega-menu).
- `[qN]` — site-search input. Submit a query to the site-search endpoint.
- `[xN]` — deferred section/items. Resolve `xN`, zero-based `xN(index,count)`, or `xN(all)`.
- `[scroll]` — resolve alone to advance one viewport; it keeps the current
  page revision and prior handles valid.

Never invent a handle. Link handles remain valid for the session; other handles
apply to the current page. After a link is introduced as `Label [lN]`, a later
bare `[lN]` means that same link at its current position.
When a response contains `[phrases: ~1=some phrase]`, replace each later `~1`
with that phrase while reading. Phrase indexes stay stable for the session; a glossary is
emitted only when new indexes are introduced.
Useful images appear in place as `alt text [mN]`; a linked image may also have
`[lN]`. Resolve `mN` for its full alt text, dimensions, and source URL.

## Efficient workflow

1. Read the initial map for title, nearby facts, repeated cards, and labelled
   deferred sections.
2. Follow a displayed product/article link only when the destination is needed:

   ```text
   POST /v2/pages/{page_id}/links/l31/follow
   ```

3. Expand a relevant disclosure, rather than requesting all hidden content:

   ```text
   POST /v2/pages/{page_id}/controls/b9/expand
   ```

4. Retrieve deferred prose by range when needed:

   ```text
   GET /v2/pages/{page_id}/text/t6?start_word=0&word_count=100
   ```

5. Search the stored page model for a phrase. This covers visible and
   below-viewport text, useful image alt text and source metadata, link labels
   and targets, disclosure labels, and form labels/options:

   ```text
   GET /v2/pages/{page_id}/search?query=dimensions
   ```

   A single match returns the relevant passage or asset; several matches return
   compact choices with their available handles.

6. Resolve multiple handles in one request when you need full URLs, text, or
   media metadata together:

   ```text
   POST /v2/pages/{page_id}/resolve
   {"ids":["l31","t6","m4","x2(12,5)"]}
   ```

7. Use a displayed site-search handle with a query when the task requires a
   new search on the current website:

   ```text
   POST /v2/pages/{page_id}/search/q1
   {"query":"Fulton coffee table"}
   ```

## Rules of thumb

- Treat nearby indented facts as belonging to their nearest heading/card.
- The primary results/feed block may list up to 100 titles and links; only its
  visible items retain full details.
- A compact prose preview is a recall hint; use its `tN` handle for exact text.
- Prefer the headline/product link on a repeated card.
- Do not infer a price, rating, delivery fee, or URL from an unlabeled value.
  Request more context when it matters.
- Ignore menus, filters, and generic controls unless an explicitly exposed
  handle is relevant to the task.
- Use the compact `Routes:` line for primary sections; open `nN` only when the
  needed route is hidden in the larger navigation tree.
- Use 1–20 IDs with `/resolve`; it is cheaper than several individual calls.

Sessions expire after five minutes of inactivity.
