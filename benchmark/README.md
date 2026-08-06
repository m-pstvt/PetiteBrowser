# Token benchmark

## Extraction fidelity

`extraction_quality.py` renders a URL once, sends the same readable primary DOM
to Crawl4AI and Petite's geometry extractor, and matches their semantic atoms
using normalized Levenshtein similarity. It exits successfully when at least
90 percent of Crawl4AI reference atoms have a Petite match scoring at least 90
percent:

```bash
.venv/bin/python benchmark/extraction_quality.py \
  'https://en.wikipedia.org/wiki/The_Inspector%27s_Teeth' \
  --output benchmark/extraction-quality-results.jsonl
```

The console output lists unmatched and partial atoms. Use `--threshold` to run
diagnostics at another threshold and `--max-misses` to control printed detail.
The reference is Crawl4AI raw Markdown, not its destructively filtered
`fit_markdown`.

For a deterministic run that makes no DNS or HTTP request, use the reduced,
attributed Wikipedia fixture:

```bash
.venv/bin/python benchmark/extraction_quality.py \
  --fixture tests/fixtures/pages/inspectors_teeth.html
```

The fixture deliberately retains representative article paragraphs, inline
links, an infobox, a caption, references, boilerplate, and hidden content. Its
expected content classes and provenance live beside the HTML in
`inspectors_teeth.expected.json` and `inspectors_teeth.metadata.json`.

`compare.py` runs the same URL, task, NVIDIA model, and API key through two
retrieval strategies:

1. Petite Browser V2, with `llm.md` as its operating instructions.
2. The complete rendered page converted to Markdown as a serve-everything
   control.

It sums the `usage` returned by NVIDIA for **every** model request. This matters
because earlier tool results are sent again in later requests. Full results,
answers, per-arm API-call counts, and tool-output sizes are appended to
`benchmark/results.jsonl`. Each arm also has a `usage_by_call` list containing
the provider-reported tokens for every individual request. The key is never
written.

## Run

Start Petite Browser in one terminal:

```bash
.venv/bin/uvicorn petite_browser.main:app --host 127.0.0.1 --port 8000
```

In another terminal, set your NVIDIA key and choose a tool-calling model:

```bash
export NVIDIA_API_KEY='your-key'
.venv/bin/python benchmark/compare.py \
  'https://www.dunelm.com/search?q=coffee+table' \
  'Find the dimensions and price for the Fulton coffee table' \
  --model 'your-nvidia-model-id'
```

## Run one Petite Browser agent

To let an OpenRouter model complete a task using the live Petite Browser page,
set `OPENROUTER_API_KEY` and run:

```bash
.venv/bin/python benchmark/agent.py \
  'https://www.dunelm.com/search?q=coffee+table' \
  'Find the dimensions and price for the Fulton coffee table'
```

The model defaults to `openrouter/auto`; select another model with
`--model`. The script appends the task to `llm.md`, opens the URL through the
local V2 API, executes tool calls until the model answers, and appends the
complete run (answer, tool calls, per-call usage, and reported cost) to
`benchmark/agent-results.jsonl`.

Useful options are `--max-steps`, `--request-timeout`, `--server`, and
`--output`.

Only one key is needed. Using the same model and key makes the comparison more
controlled; the script separates the two arms in its own log.

To compare the same OpenRouter model against a control call that receives the
Markdown from Jina Reader (`https://r.jina.ai/{URL}`):

```bash
export OPENROUTER_API_KEY='your-key'
export JINA_API_KEY='your-jina-key'
.venv/bin/python benchmark/compare_agent.py \
  'https://www.dunelm.com/search?q=coffee+table' \
  'Find the dimensions and price for the Fulton coffee table'
```

This prints both answers and token/cost totals, and appends full metadata to
`benchmark/compare-agent-results.jsonl`. Use `--model` for a specific model,
`--max-jina-chars` to cap unusually large Reader responses, or `--output` to
choose another log file.

To check the key and model independently before benchmarking:

```bash
.venv/bin/python benchmark/check_nim.py \
  --model 'mistralai/mistral-medium-3.5-128b'
```

This first calls `GET /v1/models` to verify authentication, then makes a tiny
chat completion. It never prints or saves the key. If a free endpoint is slow,
increase both scripts' inference timeout with `--timeout 600` and
`--request-timeout 600`, respectively.

## Interpreting results

Token use is only useful when both answers are correct. Check both saved
answers, repeat each case several times, and use a varied set of article,
listing, and product-detail pages. The control is full rendered Markdown—not a
provider-hosted web-search tool—because NIM tool calling requires the client to
execute external tools. This also makes the benchmark reproducible.

## Compare with exact-URL fetch

For a live-page comparison, use OpenRouter's `openrouter:web_fetch` server tool.
It fetches the supplied URL instead of relying on search-index snippets. Use the
same OpenRouter model for both arms so model quality and tokenization stay
controlled:

```bash
export OPENROUTER_API_KEY='your-key'
.venv/bin/python benchmark/compare_web_search.py \
  'https://www.dunelm.com/search?q=coffee+table' \
  'Find the dimensions and price for the Fulton coffee table' \
  --model 'mistralai/mistral-medium-3-5' \
  --control fetch \
  --engine openrouter
```

Tool use is forced with `tool_choice=required`. Exact fetches permit normal URL
redirects (such as `bbc.com` to `bbc.co.uk`); discovery searches are restricted
to the input domain. The script records tokens, cost, annotations, tool-use
metadata, and answers in `benchmark/openrouter-results.jsonl`.

Use `--control search --engine auto` only for a separate discoverability test.
Search may return cached/indexed excerpts, so it is not a fair live-page
comparison. OpenRouter and NVIDIA use different slugs for Mistral Medium 3.5:
OpenRouter's is `mistralai/mistral-medium-3-5`.
