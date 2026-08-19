# Token benchmark

The benchmark compares Petite Browser’s compact Markdown/tool workflow with
full native diagnostic Markdown. Both arms use the same rendered browser page and native Petite diagnostics.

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
local API, executes tool calls until the model answers, and appends the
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

## Reproducible demo tasks

The saved task manifest is `benchmark/tasks/demo.json`. It contains stable and dynamic read-only tasks with deterministic fact rubrics; answers do not need to match an exact sentence. Dynamic checks, such as the next GOV.UK bank holiday, are calculated at evaluation time. Run a batch against Petite Browser with:

```bash
export OPENROUTER_API_KEY='your-key'
.venv/bin/python benchmark/batch.py \
  --arms petite \
  --model 'openrouter/auto'
```

Select tasks or comparison arms explicitly:

```bash
.venv/bin/python benchmark/batch.py \
  --ids stonehenge-facts ffmpeg-synopsis \
  --arms petite jina web_search \
  --output-dir benchmark/task-runs/demo-01
```

Each task gets a JSON result containing the answer, tool trace, usage, deterministic rubric score, and errors. `--resume` skips task files already present. The default judge is deterministic; add `--llm-judge` and optionally `--judge-model` only when you want a separate model-based opinion. LLM-judge usage and cost are recorded separately and never replace the deterministic score.

The dashboard at `/` loads both the demo and cross-site coverage manifests. Use the saved-task dropdown for a single run, or select multiple tasks with the checklist and run them sequentially; use `benchmark/batch.py` for repeatable CLI batches.

The broader cross-site manifest is `benchmark/tasks/coverage.json`. It covers
BBC, Al Jazeera, TMDB, Dunelm, government sites, Ace Hardware, NOTHS, and BBC
Good Food. Live or changing tasks use manual review rubrics.

Rescore an existing batch without rerunning it. By default this prints a compact task/model/tokens/cost/tools/score/answer table:

```bash
.venv/bin/python benchmark/evaluate.py \
  benchmark/task-runs/20260818T135030Z \
  --tasks benchmark/tasks/demo.json
```

Use `--summary` for aggregate pass/score/token totals. Use `--llm-judge` only when you explicitly want a model-based second opinion; it makes new OpenRouter calls.

## Three-model, three-arm comparison

For a controlled, reproducible comparison use these five stable tasks:

| Task | Page type | What is checked |
|---|---|---|
| `stonehenge-facts` | Wikipedia facts | Official name and location |
| `inspector-teeth-government` | Wikipedia article | Government and leadership group |
| `salman-khan-profile` | Wikipedia profile | Birth date, birthplace, occupations |
| `ffmpeg-synopsis` | Reference page | Command synopsis and option groups |
| `birmingham-profile` | Wikipedia profile | Country, region, historical periods |

`benchmark/matrix.py` runs Petite Browser and Jina Reader with each selected
OpenRouter model, then runs Hyperbrowser once. Hyperbrowser uses its managed
model, so it is intentionally not repeated for every OpenRouter model. The
default matrix is:

| Arm | `~google/gemini-flash-latest` | `z-ai/glm-5.3` | `openai/gpt-5.6-luna` | Hyperbrowser managed |
|---|---:|---:|---:|---:|
| Petite Browser | 5 tasks | 5 tasks | 5 tasks | — |
| Jina Reader | 5 tasks | 5 tasks | 5 tasks | — |
| Hyperbrowser | — | — | — | 5 tasks, one run |

The six controlled cells use the same task, model, and OpenRouter key. The
Hyperbrowser column is a provider-managed baseline. Its API exposes browser
session credits, while managed Browser-Use agents also consume per-step
credits. The adapter combines both into a provider-cost estimate; managed-model
tokens are not exposed and the estimate should be checked against the
Hyperbrowser dashboard. Set the provider keys first:

```bash
export OPENROUTER_API_KEY='your-openrouter-key'
export JINA_API_KEY='your-jina-key'
export HYPERBROWSER_API_KEY='your-hyperbrowser-key'
```

Run the complete matrix (the local Petite API must already be running):

```bash
.venv/bin/python benchmark/matrix.py run \
  --output-dir benchmark/task-runs/comparison-01
```

To omit Hyperbrowser, add `--skip-hyperbrowser`. To use exact model IDs from
your OpenRouter account, pass them explicitly with `--models`; model IDs are
provider-specific and may change:

```bash
.venv/bin/python benchmark/matrix.py run \
  --models '~google/gemini-flash-latest' z-ai/glm-5.3 openai/gpt-5.6-luna \
  --skip-hyperbrowser \
  --output-dir benchmark/task-runs/comparison-01
```

Generate a README-ready Markdown matrix after the runs finish:

```bash
.venv/bin/python benchmark/matrix.py report \
  benchmark/task-runs/comparison-01 \
  --output benchmark/task-runs/comparison-01/comparison.md
```

The report starts with an aggregate grid (completion, pass rate, mean score,
tokens, cost, and average tool calls), followed by the five-task matrix and
normalized answer rows. It does not claim a result for missing or blocked
runs; those cells are shown as `—` or `error`. Do not paste credentials or raw
run logs into the public README.

### Hyperbrowser billing snapshot

Hyperbrowser does not expose managed-agent token usage through the session
endpoint, but it does return `creditsUsed`. Managed Browser-Use execution is
also billed at 20 credits per agent step. The collector includes both costs.
To fetch billing details for the Hyperbrowser sessions recorded by a local
batch and generate a README-ready section:

```bash
export HYPERBROWSER_API_KEY='your-hyperbrowser-key'
.venv/bin/python benchmark/hyperbrowser_billing.py \
  --run-dir benchmark/task-runs/comparison-01/hyperbrowser-managed
```

The script writes `billing.json` and `billing.md` beside the run results. By
default it filters to today; use `--all` to include every session in the
folder. The USD figure is a configurable estimate based on
`HYPERBROWSER_CREDIT_USD` (default `$0.001` per credit) and
`HYPERBROWSER_AGENT_STEP_CREDITS` (default `20`), not an account-wide invoice. Check the Hyperbrowser dashboard before publishing the amount. If `billing.json` exists, the matrix
report uses its final session values instead of provisional values captured
while the task was finishing.

## Local comparison page

Start the API first, then start the dashboard:

```bash
.venv/bin/python benchmark/test_page.py
```

Open <http://127.0.0.1:8090>. Enter an OpenRouter key, optionally a Jina key or Hyperbrowser key,
choose a model, URL, task, and comparison arms. The dashboard runs selected
arms as background jobs and reports progress, model tokens, provider-reported
cost, elapsed time, and arm-specific metadata. Keys are held in memory only;
the dashboard binds to localhost by default.

For an interactive equivalent of `tools/browse.py`, open
<http://127.0.0.1:8090/browse>. Enter a URL, then use commands such as `l31`,
`t1`, `b2`, `x1(all)`, `scroll`, `s dimensions`, `fm`, or `fh`. The page uses
the configured Petite API server directly. Its CORS origins default to `*` for
local debugging; set `PETITE_CORS_ORIGINS` to a comma-separated allowlist when
exposing the API beyond localhost.
