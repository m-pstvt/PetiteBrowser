#!/usr/bin/env python3
"""Serve a local tool-driven Petite Browser/Jina/OpenRouter/Hyperbrowser task dashboard."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import combinations
from typing import Any, Callable
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmark.compare import (  # noqa: E402
    PETITE_TOOL,
    PetiteTool,
    Usage,
    http_request,
    run_agent,
)
from benchmark.compare_web_search import OpenRouterClient, total_cost  # noqa: E402
from benchmark.task_eval import load_tasks  # noqa: E402
from benchmark import trial  # noqa: E402
from benchmark.trial_tasks import LIVE_TASKS, PAGES as TRIAL_PAGES, TASKS as TRIAL_TASKS  # noqa: E402

PAGE = (ROOT / "benchmark" / "test_page.html").read_text(encoding="utf-8")
TASKS_PATH = ROOT / "benchmark" / "tasks" / "demo.json"
COVERAGE_TASKS_PATH = ROOT / "benchmark" / "tasks" / "coverage.json"
BROWSE_PAGE = (ROOT / "benchmark" / "browse_page.html").read_text(encoding="utf-8")
DEFAULT_PETITE_SERVER = os.environ.get("PETITE_SERVER", "http://127.0.0.1:8000")
# PETITE_SERVER is used by dashboard workers inside Docker. The interactive
# browser page runs in the user's browser, so it needs a host-reachable URL.
PUBLIC_PETITE_SERVER = os.environ.get("PETITE_PUBLIC_SERVER", "http://127.0.0.1:8000")
TRIAL_URL = os.environ.get("PETITE_TRIAL_ORIGIN", "http://127.0.0.1:8090").rstrip("/") + "/trial"
PAGE = PAGE.replace("http://127.0.0.1:8000", DEFAULT_PETITE_SERVER)
BROWSE_PAGE = BROWSE_PAGE.replace("http://127.0.0.1:8000", PUBLIC_PETITE_SERVER)


class RunRequest(BaseModel):
    url: str = Field(min_length=8, max_length=4000)
    prompt: str = Field(min_length=1, max_length=4000)
    model: str = Field(default="openrouter/auto", min_length=1, max_length=300)
    petite: bool = True
    jina: bool = True
    web_search: bool = True
    hyperbrowser: bool = False
    petite_server: str = Field(default="http://127.0.0.1:8000", max_length=500)
    max_steps: int = Field(default=12, ge=1, le=30)
    jina_api_key: str = Field(default="", max_length=500)
    hyperbrowser_api_key: str = Field(default="", max_length=500)
    hyperbrowser_model: str = Field(default="gemini-2.5-flash", min_length=1, max_length=100)
    openrouter_api_key: str = Field(min_length=1, max_length=500)
    trial_id: str = trial.TRIAL_ID
    trial: bool = False


class ModelsRequest(BaseModel):
    openrouter_api_key: str = Field(min_length=1, max_length=500)


app = FastAPI(title="Petite Browser comparison dashboard")
_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.Lock()
_workers = ThreadPoolExecutor(max_workers=3, thread_name_prefix="comparison")


def _set_arm(job_id: str, arm: str, **updates: Any) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job["arms"].setdefault(arm, {}).update(updates)


def _jina_source(url: str, api_key: str) -> tuple[str, dict[str, str]]:
    # Jina/Cloudflare can reject Python's default urllib fingerprint even when
    # the key is valid. Match the working CLI benchmark headers and retry an
    # HTTPS-source 403 through the HTTP source URL.
    source_urls = [url]
    if url.lower().startswith("https://"):
        source_urls.append("http://" + url[8:])
    headers = {
        "Accept": "text/plain",
        "User-Agent": "Mozilla/5.0 (compatible; PetiteBrowserBenchmark/1.0)",
    }
    key = api_key.strip() or os.environ.get("JINA_API_KEY", "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    last_error: RuntimeError | None = None
    for source_url in source_urls:
        try:
            body, response_headers = http_request(
                "GET", f"https://r.jina.ai/{source_url}", headers=headers, timeout=300
            )
            # Keep the comparison practical for very large pages. The cap is
            # reported in the result so truncation is visible.
            return body[:120_000], response_headers
        except RuntimeError as error:
            last_error = error
            if source_url != source_urls[-1] and "HTTP 403" in str(error):
                continue
            raise
    assert last_error is not None
    raise last_error


JINA_TOOL = {
    "type": "function",
    "function": {
        "name": "jina_reader",
        "description": "Fetch a web page as concise Markdown. Use the supplied URL or follow a URL found in a previous page.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Absolute http(s) URL to read."},
            },
            "required": ["url"],
        },
    },
}


def _jina_arm(request: RunRequest, status: Callable[[str], None]) -> dict[str, Any]:
    started = time.monotonic()
    reads: list[dict[str, Any]] = []

    def read_page(arguments: dict[str, Any]) -> str:
        source_url = str(arguments.get("url") or request.url).strip()
        parsed = urlparse(source_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("jina_reader requires an absolute http(s) URL")
        status(f"Jina reading {parsed.netloc}{parsed.path[:45]}")
        content, response_headers = _jina_source(source_url, request.jina_api_key)
        reads.append({
            "url": source_url,
            "characters": len(content),
            "usage_tokens": response_headers.get("x-usage-tokens"),
        })
        status(f"Jina read complete ({len(content):,} chars)")
        return f"URL: {source_url}\n\n{content}"

    client = OpenRouterClient(
        api_key=request.openrouter_api_key,
        model=request.model,
        timeout=300,
    )
    agent = run_agent(
        client,
        messages=[
            {
                "role": "system",
                "content": "You have an optional jina_reader tool. Decide when you need to fetch the supplied URL or a linked page; do not assume the page contents before reading them. Complete the task concisely from retrieved evidence.",
            },
            {
                "role": "user",
                "content": f"Starting URL: {request.url}\nTask: {request.prompt}",
            },
        ],
        tools=[JINA_TOOL],
        executors={"jina_reader": read_page},
        max_steps=request.max_steps,
    )
    agent["jina_pages"] = len(reads)
    agent["jina_reads"] = reads
    agent["source_characters"] = sum(item["characters"] for item in reads)
    usage_tokens = [item["usage_tokens"] for item in reads if item.get("usage_tokens") is not None]
    agent["jina_usage_tokens"] = ", ".join(usage_tokens) if usage_tokens else None
    agent["cost"] = total_cost(agent["usage_by_call"])
    agent["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return agent

def _petite_action_message(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action") or "tool")
    handle = str(arguments.get("id") or "")
    query = " ".join(str(arguments.get("query") or "").split())
    if action == "search":
        return f"searching page for {query[:80]!r}"
    if action == "site_search":
        return f"searching site for {query[:80]!r}"
    if action == "scroll":
        return "scrolling to next viewport"
    if action == "follow":
        return f"following {handle}" if handle else "following link"
    if action == "expand":
        return f"expanding {handle}" if handle else "expanding section"
    if action == "text":
        return f"reading {handle}" if handle else "reading text"
    if action == "resolve":
        ids = arguments.get("ids") or []
        return f"resolving {', '.join(map(str, ids[:5]))}"
    if action == "items":
        ids = arguments.get("ids") or []
        return f"loading items {', '.join(map(str, ids[:5]))}"
    if action == "media":
        return f"inspecting {handle}" if handle else "inspecting media"
    if action == "navigation":
        return f"opening navigation {handle}" if handle else "opening navigation"
    return action



def _execute_petite_action(petite: PetiteTool, arguments: dict[str, Any], status: Callable[[str], None]) -> str:
    message = _petite_action_message(arguments)
    status(message)
    output = petite.execute(arguments)
    status(f"{message} — done")
    return output

def _petite_arm(request: RunRequest, status: Callable[[str], None]) -> dict[str, Any]:
    if request.trial:
        return asyncio.run(trial.model_demo(
            DEFAULT_PETITE_SERVER, request.url, request.openrouter_api_key,
            request.model, request.max_steps, status, task_id=request.trial_id,
        ))
    started = time.monotonic()
    status("opening Petite Browser")
    petite = PetiteTool(request.petite_server, request.url)
    try:
        status("agent thinking")
        guide = (ROOT / "llm.md").read_text(encoding="utf-8")
        client = OpenRouterClient(
            api_key=request.openrouter_api_key,
            model=request.model,
            timeout=300,
        )
        agent = run_agent(
            client,
            messages=[
                {
                    "role": "system",
                    "content": guide
                    + "\n\nYou start at the supplied URL. Decide when to use petite_browser; call its page action when you need to inspect the current page, then use handles for follow-up actions. Answer only after the task is supported by page evidence.",
                },
                {
                    "role": "user",
                    "content": f"Starting URL: {request.url}\nTask: {request.prompt}",
                },
            ],
            tools=[PETITE_TOOL],
            executors={"petite_browser": lambda arguments: _execute_petite_action(petite, arguments, status)},
            max_steps=request.max_steps,
        )
    finally:
        petite.close()
    agent["initial_content_characters"] = len(petite.initial_page)
    agent["cost"] = total_cost(agent["usage_by_call"])
    agent["elapsed_seconds"] = round(time.monotonic() - started, 3)
    agent["tool_call_count"] = len(agent.get("tool_calls", []))
    return agent


def _web_search_arm(request: RunRequest, status: Callable[[str], None]) -> dict[str, Any]:
    started = time.monotonic()
    status("asking OpenRouter web_search")
    client = OpenRouterClient(
        api_key=request.openrouter_api_key,
        model=request.model,
        timeout=300,
    )
    hostname = (urlparse(request.url).hostname or "").removeprefix("www.")
    parameters: dict[str, Any] = {
        "engine": "auto",
        "max_results": 5,
        "max_total_results": 5,
        "max_uses": 2,
    }
    if hostname:
        parameters["allowed_domains"] = [hostname]
    response = client.complete(
        [
            {
                "role": "system",
                "content": "You have an optional OpenRouter web_search tool restricted to the supplied site. Decide when it is needed; answer concisely from freshly retrieved evidence.",
            },
            {"role": "user", "content": f"URL: {request.url}\nTask: {request.prompt}"},
        ],
        [{"type": "openrouter:web_search", "parameters": parameters}],
        tool_choice="auto",
    )
    raw_usage = response.get("usage") or {}
    usage = Usage()
    usage.add(raw_usage)
    server_tool_use = raw_usage.get("server_tool_use") or {}
    requests_used = server_tool_use.get("web_search_requests")
    return {
        "answer": response["choices"][0]["message"].get("content") or "",
        "model_used": response.get("model") or request.model,
        "usage": asdict(usage),
        "usage_by_call": [{"call": 1, **raw_usage}],
        "cost": raw_usage.get("cost"),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "server_tool": "openrouter:web_search",
        "server_tool_requests": requests_used,
        "tool_verified": requests_used is None or int(requests_used) > 0,
    }


def _hyperbrowser_request(
    method: str,
    path: str,
    *,
    api_key: str,
    payload: dict[str, Any] | None = None,
    timeout: int = 300,
) -> dict[str, Any]:
    """Call Hyperbrowser's REST API without requiring its Python SDK."""
    raw, _ = http_request(
        method,
        f"https://api.hyperbrowser.ai/api/{path.lstrip('/')}",
        payload=payload,
        headers={"x-api-key": api_key},
        timeout=timeout,
    )
    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Hyperbrowser returned invalid JSON: {raw[:500]}") from error


def _hyperbrowser_arm(request: RunRequest, status: Callable[[str], None]) -> dict[str, Any]:
    """Run Hyperbrowser's hosted Browser-Use agent as a provider baseline.

    Hyperbrowser runs its own supported model and returns a final result and
    step trace, rather than OpenRouter token usage. An explicit browser
    session lets us read the provider's ``creditsUsed`` value afterwards.
    """
    started = time.monotonic()
    api_key = request.hyperbrowser_api_key.strip() or os.environ.get("HYPERBROWSER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("HYPERBROWSER_API_KEY is required for the Hyperbrowser comparison")

    session_id: str | None = None
    try:
        status("creating Hyperbrowser session")
        session = _hyperbrowser_request(
            "POST",
            "session",
            api_key=api_key,
            payload={"acceptCookies": True},
            timeout=120,
        )
        session_id = session.get("id")
        if not session_id:
            raise RuntimeError(f"Hyperbrowser did not return a session ID: {session}")

        status("starting Hyperbrowser Browser-Use")
        task = (
            f"Open {request.url}. Complete this task: {request.prompt}. "
            "Use only the supplied site and return a concise answer supported by the page."
        )
        started_task = _hyperbrowser_request(
            "POST",
            "task/browser-use",
            api_key=api_key,
            payload={
                "task": task,
                "llm": request.hyperbrowser_model,
                "maxSteps": request.max_steps,
                "useVision": False,
                "useVisionForPlanner": False,
                "sessionId": session_id,
                "keepBrowserOpen": True,
            },
            timeout=120,
        )
        job_id = started_task.get("jobId")
        if not job_id:
            raise RuntimeError(f"Hyperbrowser did not return a job ID: {started_task}")

        status(f"Hyperbrowser task {job_id[:12]} running")
        deadline = time.monotonic() + max(180, request.max_steps * 45)
        current_status = "pending"
        while time.monotonic() < deadline:
            state = _hyperbrowser_request(
                "GET", f"task/browser-use/{job_id}/status", api_key=api_key, timeout=60
            )
            current_status = str(state.get("status") or "unknown")
            status(f"Hyperbrowser: {current_status}")
            if current_status in {"completed", "failed", "stopped"}:
                break
            time.sleep(2)
        else:
            raise RuntimeError("Hyperbrowser task timed out")

        result = _hyperbrowser_request(
            "GET", f"task/browser-use/{job_id}", api_key=api_key, timeout=60
        )
        data = result.get("data") or {}
        steps = data.get("steps") or []

        # Session details expose provider billing information. This is
        # intentionally separate from model-token cost in the dashboard.
        billing = _hyperbrowser_request(
            "GET", f"session/{session_id}", api_key=api_key, timeout=60
        )
        credits = billing.get("creditsUsed")
        credits_number: float | None = None
        cost_usd: float | None = None
        credit_rate = float(os.environ.get("HYPERBROWSER_CREDIT_USD", "0.001"))
        agent_step_credits = float(os.environ.get("HYPERBROWSER_AGENT_STEP_CREDITS", "20"))
        agent_credits = len(steps) * agent_step_credits
        if credits is not None:
            try:
                credits_number = float(credits)
                cost_usd = (credits_number + agent_credits) * credit_rate
            except (TypeError, ValueError):
                credits_number = None

        status("Hyperbrowser task complete" if current_status == "completed" else f"Hyperbrowser task {current_status}")
        result_payload = {
            "answer": data.get("finalResult") or "",
            # Hyperbrowser does not expose the managed agent's model-token
            # accounting through this endpoint.
            "usage": {},
            "usage_by_call": [],
            "cost": None,
            "usage_unreported": True,
            "provider": "hyperbrowser_browser_use",
            "model_used": request.hyperbrowser_model,
            "provider_status": current_status,
            "provider_cost": cost_usd,
            "hyperbrowser_job_id": job_id,
            "hyperbrowser_session_id": session_id,
            "hyperbrowser_steps": len(steps),
            "hyperbrowser_credits": credits_number,
            "hyperbrowser_agent_credits": agent_credits,
            "hyperbrowser_credit_rate_usd": credit_rate,
            "hyperbrowser_agent_step_credits": agent_step_credits,
            "hyperbrowser_cost_usd": cost_usd,
            "hyperbrowser_live_url": started_task.get("liveUrl"),
            "hyperbrowser_note": "Managed-agent tokens are unreported; estimate includes session creditsUsed plus managed Browser-Use step credits.",
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
        return result_payload
    finally:
        if session_id:
            try:
                status("stopping Hyperbrowser session")
                _hyperbrowser_request(
                    "PUT", f"session/{session_id}/stop", api_key=api_key, timeout=60
                )
            except Exception:
                # The task result is still useful if cleanup races session
                # expiry; the provider dashboard remains the source of truth.
                pass


def _levenshtein_similarity(left: str, right: str) -> tuple[float, int]:
    """Return normalized character-level similarity and edit distance."""
    left = " ".join(str(left or "").casefold().split())
    right = " ".join(str(right or "").casefold().split())
    if left == right:
        return 1.0, 0
    if not left or not right:
        return 0.0, max(len(left), len(right))
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for index, left_char in enumerate(left, start=1):
        current = [index]
        for right_index, right_char in enumerate(right, start=1):
            current.append(min(
                current[-1] + 1,
                previous[right_index] + 1,
                previous[right_index - 1] + (left_char != right_char),
            ))
        previous = current
    distance = previous[-1]
    return max(0.0, 1.0 - distance / max(len(left), len(right))), distance


def _summary(job: dict[str, Any]) -> dict[str, Any]:
    named_results = [(name, arm.get("result") or {}) for name, arm in job["arms"].items()]
    results = [result for _, result in named_results]
    tokens = sum(int((result.get("usage") or {}).get("total_tokens", 0)) for result in results)
    api_calls = sum(int((result.get("usage") or {}).get("api_calls", 0)) for result in results)
    costs = [result.get("cost") for result in results if result.get("cost") is not None]
    provider_costs = [result.get("provider_cost") for result in results if result.get("provider_cost") is not None]
    similarities = []
    successful = [(name, result) for name, result in named_results if str(result.get("answer") or "").strip()]
    for (left_name, left), (right_name, right) in combinations(successful, 2):
        score, distance = _levenshtein_similarity(left.get("answer", ""), right.get("answer", ""))
        similarities.append({
            "left": left_name,
            "right": right_name,
            "score": round(score * 100, 2),
            "distance": distance,
        })
    return {
        "selected_arms": len(results),
        "total_model_tokens": tokens,
        "total_model_api_calls": api_calls,
        "reported_model_cost": round(sum(float(cost) for cost in costs), 10) if costs else None,
        "reported_provider_cost": round(sum(float(cost) for cost in provider_costs), 10) if provider_costs else None,
        "answer_similarity": similarities,
    }

def _run_job(job_id: str, request: RunRequest) -> None:
    functions: dict[str, Callable[[RunRequest, Callable[[str], None]], dict[str, Any]]] = {}
    if request.petite:
        functions["petite"] = _petite_arm
    if request.jina:
        functions["jina"] = _jina_arm
    if request.web_search:
        functions["web_search"] = _web_search_arm
    if request.hyperbrowser:
        functions["hyperbrowser"] = _hyperbrowser_arm

    def run_one(name: str, function: Callable[..., dict[str, Any]]) -> tuple[str, dict[str, Any]]:
        _set_arm(job_id, name, status="running", message="starting")
        try:
            result = function(request, lambda message: _set_arm(job_id, name, message=message))
            return name, {"status": "done", "message": "complete", "result": result}
        except Exception as error:  # surfaced in the UI, without exposing the key
            return name, {"status": "error", "message": f"{type(error).__name__}: {error}"}

    if len(functions) == 1:
        name, function = next(iter(functions.items()))
        name, result = run_one(name, function)
        _set_arm(job_id, name, **result)
    else:
        futures = [_workers.submit(run_one, name, function) for name, function in functions.items()]
        for future in as_completed(futures):
            name, result = future.result()
            _set_arm(job_id, name, **result)

    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job["status"] = "complete"
            job["finished_at"] = datetime.now(timezone.utc).isoformat()
            job["summary"] = _summary(job)


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(PAGE)


@app.get("/browse", response_class=HTMLResponse)
@app.get("/watch", response_class=HTMLResponse)
async def browse() -> HTMLResponse:
    return HTMLResponse(BROWSE_PAGE)


@app.get("/api/tasks")
async def tasks() -> dict[str, Any]:
    try:
        values: list[dict[str, Any]] = [{"id": trial.TRIAL_ID, "title": "Warehouse quickstart", "suite": "trial", "url": TRIAL_URL,
                                        "prompt": trial.TRIAL_PROMPT, "trial": True}]
        values.extend({"id": task_id, "title": task["title"], "suite": "V3 interactions", "url": f"{TRIAL_URL}/{task['path']}",
                       "prompt": task["prompt"], "trial": True} for task_id, task in TRIAL_TASKS.items())
        values.extend({"id": task_id, "title": task["title"], "suite": "Live V3", "url": task["url"],
                       "prompt": task["prompt"], "trial": True, "challenge": task.get("challenge", False)}
                      for task_id, task in LIVE_TASKS.items())
        for suite, path in (("demo", TASKS_PATH), ("coverage", COVERAGE_TASKS_PATH)):
            for task in load_tasks(path):
                task = {**task, "suite": suite}
                task["prompt"] = str(task["prompt"]).replace("{SystemDate}", date.today().isoformat())
                values.append(task)
    except Exception as error:
        raise HTTPException(status_code=500, detail=f"could not load task list: {error}") from error
    return {"tasks": values}


@app.get("/trial", response_class=HTMLResponse)
async def trial_home() -> HTMLResponse:
    return HTMLResponse(trial.HOME)


@app.get("/trial/stock", response_class=HTMLResponse)
async def trial_stock() -> HTMLResponse:
    return HTMLResponse(trial.STOCK)


@app.get("/trial/{page}", response_class=HTMLResponse)
async def trial_page(page: str) -> HTMLResponse:
    if page not in TRIAL_PAGES:
        raise HTTPException(404, "Unknown trial page")
    return HTMLResponse(TRIAL_PAGES[page])


@app.post("/api/trial/smoke")
async def trial_smoke() -> dict[str, Any]:
    try:
        return await trial.smoke(DEFAULT_PETITE_SERVER, TRIAL_URL)
    except Exception as error:
        raise HTTPException(502, f"Trial failed: {error}") from error


@app.post("/api/models")
async def models(request: ModelsRequest) -> dict[str, Any]:
    try:
        body, _ = http_request(
            "GET",
            "https://openrouter.ai/api/v1/models",
            headers={"Authorization": f"Bearer {request.openrouter_api_key}"},
            timeout=60,
        )
        data = json.loads(body)
    except Exception as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    values = []
    for item in data.get("data", []):
        if item.get("id"):
            values.append({"id": item["id"], "name": item.get("name") or item["id"]})
    values.sort(key=lambda value: value["id"])
    return {"models": values}


@app.post("/api/run")
async def run(request: RunRequest) -> dict[str, str]:
    if request.trial:
        task = LIVE_TASKS.get(request.trial_id) or TRIAL_TASKS.get(request.trial_id)
        if task is None and request.trial_id != trial.TRIAL_ID:
            raise HTTPException(422, "Unknown interaction preset")
        request = request.model_copy(update={
            "url": (task.get("url") or f"{TRIAL_URL}/{task['path']}") if task else TRIAL_URL,
            "prompt": task["prompt"] if task else trial.TRIAL_PROMPT, "petite": True,
            "jina": False, "web_search": False, "hyperbrowser": False,
        })
    parsed = urlparse(request.url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=422, detail="url must be an absolute http(s) URL")
    if not (request.petite or request.jina or request.web_search or request.hyperbrowser):
        raise HTTPException(status_code=422, detail="select at least one comparison")
    job_id = f"job_{uuid4().hex[:12]}"
    arms = {
        name: {"status": "queued", "message": "waiting"}
        for name, enabled in (
            ("petite", request.petite),
            ("jina", request.jina),
            ("web_search", request.web_search),
            ("hyperbrowser", request.hyperbrowser),
        )
        if enabled
    }
    with _jobs_lock:
        _jobs[job_id] = {
            "id": job_id,
            "status": "running",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "url": request.url,
            "prompt": request.prompt,
            "model": request.model,
            "arms": arms,
        }
    _workers.submit(_run_job, job_id, request)
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
async def job(job_id: str) -> dict[str, Any]:
    with _jobs_lock:
        value = _jobs.get(job_id)
        if value is None:
            raise HTTPException(status_code=404, detail="unknown job")
        return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
