# Petite Browser

<!-- mcp-name: io.github.m-pstvt/petite-browser -->

Petite Browser is a free and open-source, Markdown-first browser layer for LLM
agents. It is designed for reading web pages and navigating them with a small,
focused context rather than exposing an entire rendered page at once.

## Try it in five minutes

The published image supports **Linux amd64**. There is no native ARM64 image
yet, and the demo has not been validated on Apple Silicon.

Start the API and dashboard with Docker Compose. No checkout, Python setup,
or API keys are needed for the smoke check:

```bash
curl -fsSLO https://raw.githubusercontent.com/m-pstvt/PetiteBrowser/main/compose.trial.yaml
PETITE_IMAGE=ghcr.io/m-pstvt/petite-browser:v0.1.6 docker compose -f compose.trial.yaml up -d
```

1. Open [the dashboard](http://127.0.0.1:8090/) and click **Run no-key check**.
   Petite opens the sample warehouse, follows **Stock lookup**, and submits
   a synthetic form. Expect **Passed: 12 units in stock, £18.50 per unit**.
2. Optionally, click **Try with a model**. The warehouse preset is selected
   automatically. Enter your OpenRouter key, pick a tool-calling model (for
   example, `openai/gpt-6-luna`), and click **Execute tasks**. The model
   uses the V3 MCP tools and should return the same quantity and price.
   This step incurs model charges.

For more than a smoke test, click **Try V3 interactions**. It preselects
three synthetic tasks: a shipping quote with a dependent dropdown and
checkbox, a fitment dialog with a price comparison, and two depot lookups
that require fresh form handles after navigation. These run only against
Petite V3 and use no personal or real vehicle data.

The dashboard separates **V3 interactions** (synthetic), **Live V3** (public
sites), and **Reading comparisons** (comparison providers). Live V3 includes
GOV.UK redundancy and public-address council lookups, the US Naval Observatory's
sunrise and sunset form, and the National Weather Service's wind-chill calculator.
Wind chill is marked as a challenge: a model can submit the form correctly but
fail to read the updated field. None of these tasks makes an application,
booking, or purchase. Keep the synthetic tasks for release checks.

To watch the agent, set your own `PETITE_WATCH_KEY` (at least 32 bytes) before
starting Compose. Open [Live sessions](http://127.0.0.1:8090/watch), enter that
key, and connect before clicking **Execute tasks**. The trial binds both ports
to localhost. Stop it with `docker compose -f compose.trial.yaml down`.

### What the agent sees

Petite shows the destination label without repeating the full URL. For example,
the [GOV.UK council lookup](https://www.gov.uk/find-local-council) returned:

```text
- Your local authority is City of Westminster.
- Go to City of Westminster website [l34]
```

If the task asks for the URL, the agent calls `resolve_handles` with `["l34"]`
and the current session ID. It gets the exact destination without opening it:

```text
- [l34] Go to City of Westminster website — https://www.westminster.gov.uk/
```

## Why use it?

Petite Browser helps agents:

- spend fewer tokens on boilerplate and repeated page chrome;
- preserve the hierarchy and proximity that people use when reading a page;
- focus smaller models on the useful content;
- reduce exposure to prompt-injection text hidden in boilerplate or irrelevant
  page content by summarizing and serving details on demand;
- explore additional details only when they are needed; and
- navigate articles, news pages, product pages, documentation, tables, and
  search results through short, stable handles.

The goal is not to hide information permanently. The first response exposes a
compact reading view, while links, disclosures, text ranges, media, repeated
items, and lower viewports can be requested on demand.

## Live V3 trial

On 2026-12-10, `qwen/qwen3.8-flash` returned answers for all four **Live V3**
presets, including a multi-page GOV.UK calculator and a wind-chill result
displayed in a form field. The batch used **295,351 model tokens** and cost
**1.88¢** in reported model charges. Reproduce it from **Live V3** in the
dashboard. This was one run, not a verified accuracy score or a comparison with
V2 or other tools.

## Read-only benchmark snapshot

This earlier read-only benchmark predates the V3 MCP default. Five tasks were
run with the same prompts and pages. On this set, Petite Browser used 26–55%
fewer model tokens than the Jina Reader arm for the same model, with comparable
or better task accuracy. These results do not measure V3 MCP.

| Arm / model | Correct | Model tokens | Model cost (¢) |
|---|---:|---:|---:|
| Petite / `openai/gpt-5.6-luna` | 5/5 (100%) | 60,027 | 0.99¢ |
| Jina / `openai/gpt-5.6-luna` | 4/5 (96%) | 133,783 | 3.38¢ |
| Petite / `~google/gemini-flash-latest` | 5/5 (100%) | 111,111 | 4.46¢ |
| Jina / `~google/gemini-flash-latest` | 5/5 (100%) | 150,958 | 7.50¢ |
| Petite / `z-ai/glm-5.3` | 5/5 (100%) | 81,801 | 5.79¢ |
| Jina / `z-ai/glm-5.3` | 5/5 (100%) | 136,345 | 19.20¢ |
| Hyperbrowser / managed model | 5/5 (100%) | unreported | ~24.34¢* |

*Hyperbrowser reports session credits rather than model tokens; the amount is
an adapter estimate from the billing snapshot, not an account invoice. Costs
are shown in cents, rounded to two decimal places. These
are illustrative local measurements, not a guarantee for every site or model.
See the [benchmark instructions](benchmark/README.md#three-model-three-arm-comparison)
for methodology and rerun commands.

## What it is—and is not

Petite Browser is primarily a reading and navigation layer. It is not intended
to be a general-purpose writing, purchasing, or page-modification agent.

It does not:

- provide general web search or SERP crawling;
- solve CAPTCHAs;
- bypass bot detection, rate limits, paywalls, or other access controls; or
- guarantee that every visual detail or interaction on every website will be
  represented perfectly.

V3 tries to reject optional cookies when a consent banner offers a clear
rejection or an identifiable set of optional settings. It leaves ambiguous
consent banners and other dialogs visible for inspection instead of accepting
optional cookies automatically.

Recognized Cloudflare challenge or denial pages return a short `[blocked]`
message rather than an empty page or a long content wait. Petite Browser
reports the restriction without attempting to solve it.

Search engines may restrict automated traffic. Use a search provider or search
API for discovery, then use Petite Browser to navigate and read the resulting
pages.

## Agent interaction

The Markdown response uses short handles for follow-up actions:

| Handle | Action |
| --- | --- |
| `lN` | Follow a link |
| `nN` | Open navigation details |
| `bN` | Expand a disclosure or accordion |
| `xN(...)` | Retrieve deferred repeated items |
| `tN` | Retrieve complete text |
| `mN` | Inspect media details |
| `s words` | Search the current page |
| `qN query` | Use the site’s own search control |
| `scroll` | Load the next viewport |
| `fm` / `fh` | Retrieve diagnostic full Markdown or HTML |

Use [`AGENTS.md`](AGENTS.md) for MCP and [`llm.md`](llm.md) for direct V2 HTTP.

## Quick start with Docker

Build and start the API:

```bash
docker build -t petite-browser .
docker run --rm -p 8000:8000 petite-browser
```

The API is then available at `http://127.0.0.1:8000`.

To run the local MCP adapter from a repository checkout after the API is running:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/petite-browser-mcp --server http://127.0.0.1:8000
```

Configure your MCP client to launch `petite-browser-mcp` over stdio. It uses
the V3 browser API by default; pass `--api-version v2` to use the previous
reading-only interface.

Start the Docker API first. Replace the URL with the backend address reachable
from the MCP client, or set `PETITE_SERVER` in the client's environment. The
adapter speaks stdio; the API port is not an MCP endpoint.

V3 MCP can prepare a draft in supported native forms. Resolve a listed form
handle to see fields and choice handles, then use `fill_form` with text,
option handles, or booleans. Resolve the form again after revealing conditional
fields. Fill results report immediate retention and native validation without
repeating the supplied values. Passwords and file uploads are not supported.

Draft filling does not click Submit, but it dispatches input and change events.
Sites can react to those edits, including autosaving. Use trusted pages and
synthetic data for testing; tool arguments can still be visible to the MCP
client or model provider.

In the agent-owned browser, use `browser_action` with a button handle from
the resolved form or from `overlay`. This includes Search and other native
buttons. Clicks may submit data or make changes on the site; the agent host
is responsible for limiting actions to the user's task. No review key is
needed for MCP button actions.

For controlled multi-step testing, set `PETITE_DRAFT_REVIEW_KEY` (at least
32 bytes) on the API and select V3 in the browser debugger. Resolve a draft
form, then use `review FORM BUTTON` with a listed button handle. The debugger
shows the exact label and page before asking you to approve. The approval is
short-lived and bound to that session, page, and button. Native submit
buttons are unavailable in this debugger review path. Use this only
with a trusted deployment and a protected connection: even a non-submit
button can run a site's JavaScript or send data. Do not give the review key
to the model.

To run the offline MCP release checks, install Playwright Chromium and run:

```bash
.venv/bin/python -m playwright install chromium
PETITE_RUN_RELEASE_GATE=1 .venv/bin/python -m pytest -q -s tests/test_release_gate.py
```

The checks start their own loopback servers and use no API key or live sites.
They verify navigation and search on both API versions, plus stacked dialogs,
reload recovery, and draft forms on the default version. They print tool calls, response
characters, and elapsed time; they do not measure model tokens.

V3 shows compact collection counts without hiding additional rows. When a page
reports a larger count, V3 distinguishes the captured rows from that total.
Set `PETITE_V3_COLLECTION_PREVIEW=0` on the API service to restore the old
collection labels. Set it to `1` to try deferring labelled secondary collections
with at least 6,000 rendered row characters behind existing `x…` handles.
That cutoff is experimental; automatic deferral is off by default. V2 is unchanged.

To run the API and comparison dashboard together:

```bash
docker compose up --build
```

Open:

- API: `http://127.0.0.1:8000`
- comparison dashboard: `http://127.0.0.1:8090`
- interactive debugger: `http://127.0.0.1:8090/browse`

To follow an agent-owned browser, set `PETITE_WATCH_KEY` (at least 32 bytes)
on the API container and open **Live sessions** at `/watch` on the dashboard.
Connect once with the key before starting an agent task. The newest session
opens automatically by default, or you can select another active session.
For a session you opened in the debugger, **Watch this session** still works
without discovery. Screenshots fit the panel width; scroll the image to see
the bottom without moving the agent's browser. The view updates roughly
every 2.5 seconds and pauses when hidden. A one-line caption shows the most
recent browser action, including short search terms but not draft field values.
Watching does not extend the session lifetime, record frames, or send
screenshots to the model.

The watch key gives access to **all** active sessions on that API instance.
Use it only on trusted, access-controlled deployments with a protected
connection. Screenshots can show personal details. Keep the key out of
agent prompts and tool arguments.

If those host ports are already in use, override the mappings:

```bash
PETITE_API_PORT=18000 PETITE_DASHBOARD_PORT=18090 docker compose up --build
```

Then use `http://127.0.0.1:18090` for the dashboard and
`http://127.0.0.1:18000` for the API. If the dashboard is opened from another
machine, set the public API address to an address reachable by that machine:

```bash
PETITE_API_PORT=18000 PETITE_DASHBOARD_PORT=18090 \
PETITE_PUBLIC_SERVER=http://192.168.1.20:18000 \
docker compose up --build
```

## Local development

The project requires Python 3.10 or newer and Playwright Chromium.

```bash
python -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m playwright install chromium
.venv/bin/uvicorn petite_browser.main:app --host 127.0.0.1 --port 8000
```

Run the test suite with:

```bash
.venv/bin/pytest -q
```

## Included tools and comparisons

The repository includes:

- `tools/browse.py`, a terminal debugger for opening pages and using handles;
- the `/browse` web debugger for inspecting sessions interactively;
- a comparison dashboard for running Petite Browser, Jina Reader, OpenRouter
  web search, and optional Hyperbrowser comparisons;
- a local MCP server exposing the same browser session actions over stdio; and
- benchmark scripts for recording token, cost, answer, and latency metrics.

The reproducible five-task comparison matrix is documented in
[`benchmark/README.md`](benchmark/README.md#three-model-three-arm-comparison).
It compares Petite Browser and Jina Reader across three controllable models,
with one Hyperbrowser managed-model baseline. The report records correctness,
tokens, cost, and tool calls; provider keys and live measurements are kept
outside the repository.

Comparison providers require your own keys. Keys entered into the local
dashboard are used by that process and are not supplied by this project.

The comparison tools are for experiments, not a guarantee that one provider
will outperform another on every task.

## Security

The API and local dashboard do not provide production authentication by default.
Bind them to localhost or a trusted private network, or put them behind an
authenticated HTTPS reverse proxy before exposing them beyond your machine.
The default CORS policy is permissive for local debugging and should be
restricted with `PETITE_CORS_ORIGINS` in a controlled deployment. Do not place
API keys in URLs, source files, benchmark logs, or client-side code.

See [SECURITY.md](SECURITY.md) for deployment and vulnerability-reporting guidance.

## Privacy and storage

Petite Browser is designed to run locally or in infrastructure you control.
The project does not include telemetry, analytics, or a hosted browsing
service.

- Live browser sessions are held in memory and expire.
- Page contents are fetched by the machine or container running Petite Browser.
- The local comparison dashboard keeps submitted provider keys in memory for
  the running process.
- Benchmark commands may intentionally write local JSONL files containing
  prompts, answers, tool calls, usage, costs, and timing data.

Review the benchmark output files before sharing them.

## Limitations and responsible use

Websites vary in their HTML, CSS, JavaScript, accessibility metadata, loading
behavior, and access controls. Extraction quality and latency will therefore
vary. Petite Browser does not defeat CAPTCHAs or other bot deterrents, and it
should not be used to evade a website’s terms, access restrictions, privacy
controls, copyright requirements, or rate limits.

The compact view can reduce a model’s exposure to irrelevant or hidden page
instructions, but it is not a prompt-injection prevention boundary. Summaries,
link labels, expanded text, and interaction results can still contain
untrusted instructions. Treat web content as data, apply your own model and
tool-use policies, and require confirmation before consequential actions.

You are responsible for the URLs you access, the requests you send, and the
data you process.

## Project status

Petite Browser is experimental and reading-first. The local MCP server
supports navigation and page controls over stdio, including filters, sorting,
form fields and buttons, dismissing supported dialogs, and reloading on demand.
Hosts should restrict those tools to actions appropriate for the user's task.

## License

Petite Browser is licensed under the [GNU Affero General Public License,
version 3](https://www.gnu.org/licenses/agpl-3.0.html). The complete license
text is in [`LICENSE`](LICENSE).

AGPLv3 permits commercial use, modification, and redistribution when its terms
are followed. In particular, modified versions offered to users over a
network must provide the corresponding source under the AGPLv3 terms.

If you need terms that are not compatible with AGPLv3—for example, proprietary
embedding, closed-source redistribution, or a commercial support arrangement—
Commercial licensing details will be published separately. A commercial license is optional; it is not required for compliant
AGPLv3 use.

## No warranty

This project is provided for evaluation and use at your own risk. It is
provided without warranties of any kind, express or implied. To the maximum
extent permitted by law, the authors and contributors accept no liability for
loss, damage, service interruption, inaccurate extraction, or consequences
arising from its use.

## Contributing

Bug reports, extraction examples, documentation improvements, and focused pull
requests are welcome. Please avoid including private page content, API keys,
or benchmark logs containing sensitive information in issues or patches.
