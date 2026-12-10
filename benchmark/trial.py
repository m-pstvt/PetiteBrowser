"""Self-contained V3 trial; no live shopping sites or personal data."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from pathlib import Path
import json
import posixpath
import re
from time import monotonic
from urllib.parse import unquote, urlsplit

from benchmark.compare import Usage
from benchmark.compare_web_search import OpenRouterClient, total_cost
from benchmark.trial_tasks import LIVE_TASKS, TASKS
from petite_browser.mcp_server import PetiteAPI, _server

ROOT = Path(__file__).resolve().parents[1]
TRIAL_ID = "trial-warehouse"
TRIAL_PROMPT = ("Open the Stock lookup from the warehouse home page. Look up product DEMO-42 "
                "in depot North. Report the displayed stock quantity and unit price. "
                "Use only the sample website.")
EXPECTED = "12 units in stock, £18.50 per unit"
HOME = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Demo warehouse</title>
<main><h1>Demo warehouse</h1><p>Check stock and prices for synthetic products.</p>
<a href="/trial/stock">Stock lookup</a></main></html>"""
STOCK = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Stock lookup</title>
<main><h1>Stock lookup</h1><form aria-label="Stock lookup" onsubmit="lookup(event)">
<label>Product code <input name="product" required></label>
<label>Depot <input name="depot" required></label><button>Check stock</button></form>
<section id="result" hidden><h2>Lookup result</h2><p id="availability"></p></section></main>
<script>
function lookup(event) {
  event.preventDefault();
  const values = new FormData(event.currentTarget);
  document.getElementById('availability').textContent =
    values.get('product').trim().toUpperCase() === 'DEMO-42' &&
    values.get('depot').trim().toLowerCase() === 'north'
      ? 'DEMO-42 at North: 12 units in stock, £18.50 per unit.'
      : 'No matching sample stock. Check the product code and depot.';
  document.getElementById('result').hidden = false;
}
</script></html>"""


def extract(pattern: str, text: str) -> str:
    match = re.search(pattern, text)
    if not match:
        raise RuntimeError("The trial did not reach the expected browser state.")
    return match[1]


def live_link_allowed(start_url, target, prefix):
    if not prefix:
        return False
    start, end = urlsplit(start_url), urlsplit(target)
    path = posixpath.normpath(unquote(end.path))
    return ((start.scheme, start.netloc) == (end.scheme, end.netloc)
            and (path == prefix or path.startswith(prefix + "/")))


class Trial:
    def __init__(self, server, url, *, live_case=None):
        self.mcp = _server(PetiteAPI(server))
        self.url = url
        self.session = ""
        self.live_case = live_case

    async def call(self, name, **args):
        if name == "open_page":
            if self.session:
                return "[error:TRIAL_ALREADY_OPEN] Use the current session."
            args = {"url": self.url}
        elif self.session:
            args["session_id"] = self.session
        if name == "follow_link" and self.live_case is not None:
            resolved = await self.call("resolve_handles", handle_ids=[args["link_id"]])
            target = re.search(r" — (https?://\S+)\s*$", resolved, re.M)
            if not target or not live_link_allowed(self.url, target[1], self.live_case.get("follow_prefix")):
                return "[error:TRIAL_LINK_OUT_OF_SCOPE] Stay within the selected calculator."
        result = await self.mcp.call_tool(name, args)
        blocks = result[0] if isinstance(result, tuple) else result
        output = "\n".join(block.text for block in blocks if block.type == "text")
        if name == "open_page":
            self.session = extract(r"\[session:([^\]]+)\]", output)
        return output

    async def close(self):
        if self.session:
            await self.call("close_session")


async def smoke(server, url):
    trial = Trial(server, url)
    try:
        home = await trial.call("open_page")
        link = extract(r"Stock lookup \[(l\d+)\]", home)
        stock = await trial.call("follow_link", link_id=link)
        form = extract(r"\[(f[\w-]+)\]", stock)
        fields = await trial.call("resolve_handles", handle_ids=[form])
        product = extract(r"Product code \[(e[\w-]+)\]", fields)
        depot = extract(r"Depot \[(e[\w-]+)\]", fields)
        button = extract(r"Check stock \[(j[\w-]+)\]", fields)
        filled = await trial.call("fill_form", form_id=form, values={product: "DEMO-42", depot: "North"})
        if filled.count("edited; retained") != 2:
            raise RuntimeError("The trial fields did not retain their values.")
        result = await trial.call("browser_action", action=button)
        if EXPECTED not in result:
            raise RuntimeError("The trial form did not show the expected result.")
        return {"status": "passed", "checks": ["Open page", "Follow link", "Fill and submit form"],
                "result": EXPECTED}
    finally:
        await trial.close()


async def model_demo(server, url, key, model, max_steps, status, *, task_id=TRIAL_ID):
    started = monotonic()
    live_case = LIVE_TASKS.get(task_id)
    trial = Trial(server, url, live_case=live_case)
    allowed = {"open_page", "follow_link", "get_page", "search_page", "get_text",
               "resolve_handles", "fill_form", "browser_action", "overlay"}
    if live_case:
        allowed.add("search_accessibility_tree")
    tools = [{"type": "function", "function": {"name": tool.name, "description": tool.description,
                                              "parameters": tool.inputSchema}}
             for tool in await trial.mcp.list_tools() if tool.name in allowed]
    client = OpenRouterClient(api_key=key, model=model, timeout=90, max_tokens=3200)
    guide = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    case = live_case or TASKS.get(task_id)
    prompt = case["prompt"] if case else TRIAL_PROMPT
    messages = [{"role": "system", "content": guide},
                {"role": "user", "content": f"Starting URL: {url}\nTask: {prompt}"}]
    usage = Usage()
    turns, actions = [], []
    evidence = set()
    blocked = False
    answer = ""
    finish_reason = None
    model_used = model
    try:
        for turn in range(max_steps + 1):
            final_only = turn == max_steps
            if final_only:
                messages.append({"role": "user", "content": "Answer from the evidence already collected."})
            response = await asyncio.to_thread(client.complete, messages, [] if final_only else tools,
                                               tool_choice="none" if final_only else "auto")
            data = response.get("usage") or {}
            usage.add(data)
            turns.append(data)
            model_used = response.get("model") or model_used
            choice = response["choices"][0]
            finish_reason = choice.get("finish_reason")
            message = choice["message"]
            calls = message.get("tool_calls") or []
            if not calls or final_only:
                answer = message.get("content") or ""
                break
            messages.append(message)
            for entry in calls:
                function = entry["function"]
                name = function["name"]
                status(name.replace("_", " "))
                try:
                    output = (await trial.call(name, **json.loads(function["arguments"] or "{}"))
                              if name in allowed else "[error:TOOL_NOT_AVAILABLE]")
                except Exception:
                    output = "[error:TRIAL_TOOL_FAILED] Check the arguments and current page."
                actions.append(name)
                if "[blocked" in output.casefold():
                    blocked = True
                for expected in case["evidence"] if case else (EXPECTED,):
                    if expected.casefold() in output.casefold():
                        evidence.add(expected)
                messages.append({"role": "tool", "tool_call_id": entry["id"], "content": output})
                if blocked:
                    answer = "[blocked] The site returned an access challenge. The trial stopped without retrying."
                    break
            if blocked:
                break
    finally:
        await trial.close()
    required_facts = case["facts"] if case else (r"\b12\b", r"18\.50")
    expected_evidence = case["evidence"] if case else (EXPECTED,)
    checked = all(item in evidence for item in expected_evidence) and all(
        re.search(pattern, answer, re.I) for pattern in required_facts
    )
    check = ("Site access blocked" if blocked else "Matched expected facts and browser evidence" if checked
             else "Expected facts or browser evidence missing")
    return {"answer": answer, "model_used": model_used, "finish_reason": finish_reason,
            "trial_check": check,
            "tool_call_count": len(actions), "usage": asdict(usage), "cost": total_cost(turns),
            "elapsed_seconds": round(monotonic() - started, 3)}
