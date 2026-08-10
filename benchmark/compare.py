#!/usr/bin/env python3
"""Compare Petite Browser retrieval with a full rendered-Markdown baseline."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import sys
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from petite_browser.browser import BrowserSession  # noqa: E402


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    api_calls: int = 0

    def add(self, usage: dict[str, Any] | None) -> None:
        usage = usage or {}
        prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0
        completion_tokens = usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0
        self.prompt_tokens += int(prompt_tokens)
        self.completion_tokens += int(completion_tokens)
        reported_total = usage.get("total_tokens")
        self.total_tokens += int(
            reported_total
            if reported_total is not None
            else prompt_tokens + completion_tokens
        )
        self.api_calls += 1


def http_request(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 180,
) -> tuple[str, dict[str, str]]:
    body = json.dumps(payload).encode() if payload is not None else None
    request_headers = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    try:
        with urlopen(Request(url, data=body, headers=request_headers, method=method), timeout=timeout) as response:
            return response.read().decode(), dict(response.headers.items())
    except HTTPError as error:
        detail = error.read().decode(errors="replace").strip()
        raise RuntimeError(f"{method} {url} returned HTTP {error.code}: {detail}") from error
    except (TimeoutError, socket.timeout) as error:
        raise RuntimeError(f"{method} {url} timed out after {timeout}s") from error
    except URLError as error:
        raise RuntimeError(f"{method} {url} could not be reached: {error.reason}") from error


class NimClient:
    def __init__(self, *, api_key: str, model: str, base_url: str, timeout: int) -> None:
        self.api_key = api_key
        self.model = model
        self.endpoint = f"{base_url.rstrip('/')}/chat/completions"
        self.timeout = timeout

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        raw, _ = http_request(
            "POST",
            self.endpoint,
            payload={
                "model": self.model,
                "messages": messages,
                "tools": tools,
                "tool_choice": "auto",
                "temperature": 0,
                "max_tokens": 800,
            },
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=self.timeout,
        )
        data = json.loads(raw)
        if not data.get("choices"):
            raise RuntimeError(f"NIM returned no choices: {raw[:500]}")
        return data


PETITE_TOOL = {
    "type": "function",
    "function": {
        "name": "petite_browser",
        "description": "Interact with the current Petite Browser page using its compact handles.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["page", "follow", "expand", "text", "search", "site_search", "resolve", "scroll", "items", "media", "navigation"],
                },
                "id": {"type": "string", "description": "A displayed lN, bN, qN, tN, mN, nN, or xN handle."},
                "ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "One to twenty displayed handles for resolve.",
                },
                "query": {"type": "string", "description": "Words for page search or a displayed site-search qN handle."},
                "start_word": {"type": "integer", "minimum": 0},
                "word_count": {"type": "integer", "minimum": 1, "maximum": 500},
            },
            "required": ["action"],
        },
    },
}

FULL_PAGE_TOOL = {
    "type": "function",
    "function": {
        "name": "read_full_page",
        "description": "Return the complete rendered page converted to Markdown.",
        "parameters": {"type": "object", "properties": {}},
    },
}


class PetiteTool:
    def __init__(self, server: str, url: str) -> None:
        self.server = server.rstrip("/")
        body, headers = http_request(
            "POST",
            f"{self.server}/v2/sessions",
            payload={"url": url},
            headers={"Accept": "text/markdown"},
        )
        lowered = {key.lower(): value for key, value in headers.items()}
        self.session_id = lowered["x-session-id"]
        self.page_id = lowered["x-page-id"]
        self.initial_page = body

    def _call(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
    ) -> str:
        body, headers = http_request(
            method,
            f"{self.server}{path}",
            payload=payload,
            headers={"Accept": "text/markdown", "X-Session-Id": self.session_id},
        )
        lowered = {key.lower(): value for key, value in headers.items()}
        self.page_id = lowered.get("x-page-id", self.page_id)
        return body

    def execute(self, arguments: dict[str, Any]) -> str:
        action = arguments["action"]
        page = f"/v2/pages/{self.page_id}"
        if action == "page":
            return self._call("GET", page)
        if action == "follow":
            return self._call("POST", f"{page}/links/{arguments['id']}/follow")
        if action == "expand":
            return self._call("POST", f"{page}/controls/{arguments['id']}/expand")
        if action == "text":
            query = urlencode(
                {
                    "start_word": arguments.get("start_word", 0),
                    "word_count": arguments.get("word_count", 100),
                }
            )
            return self._call("GET", f"{page}/text/{arguments['id']}?{query}")
        if action == "search":
            return self._call("GET", f"{page}/search?{urlencode({'query': arguments['query']})}")
        if action == "site_search":
            return self._call("POST", f"{page}/search/{arguments['id']}", payload={"query": arguments["query"]})
        if action == "resolve":
            return self._call("POST", f"{page}/resolve", payload={"ids": arguments["ids"]})
        if action == "scroll":
            return self._call("POST", f"{page}/resolve", payload={"ids": ["scroll"]})
        if action == "items":
            return self._call("POST", f"{page}/items", payload={"ids": arguments["ids"]})
        if action == "media":
            return self._call("GET", f"{page}/media/{arguments['id']}")
        if action == "navigation":
            return self._call("GET", f"{page}/navigation/{arguments['id']}")
        raise ValueError(f"unsupported Petite Browser action: {action}")

    def close(self) -> None:
        try:
            http_request("DELETE", f"{self.server}/v2/sessions/{self.session_id}")
        except Exception:
            pass


async def full_page_markdown(url: str) -> str:
    """Return the native unsuppressed V2 diagnostic Markdown control."""
    browser = BrowserSession()
    await browser.open()
    try:
        await browser.navigate(url)
        await browser.dismiss_transient_overlays()
        return await browser.diagnostic_markdown()
    finally:
        await browser.close()


def run_agent(
    client: NimClient,
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    executors: dict[str, Callable[[dict[str, Any]], str]],
    max_steps: int,
) -> dict[str, Any]:
    usage = Usage()
    usage_by_call: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    started = time.monotonic()
    answer = ""
    model_used = None

    for call_number in range(1, max_steps + 1):
        response = client.complete(messages, tools)
        model_used = response.get("model") or model_used
        usage.add(response.get("usage"))
        usage_by_call.append({"call": call_number, **(response.get("usage") or {})})
        message = response["choices"][0]["message"]
        messages.append(message)
        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            answer = message.get("content") or ""
            break

        for tool_call in tool_calls:
            name = tool_call["function"]["name"]
            arguments: dict[str, Any] = {}
            try:
                arguments = json.loads(tool_call["function"].get("arguments") or "{}")
                output = executors[name](arguments)
                error = None
            except Exception as exc:
                output = f"[tool-error] {type(exc).__name__}: {exc}"
                error = str(exc)
            calls.append(
                {
                    "name": name,
                    "arguments": arguments,
                    "output_characters": len(output),
                    "error": error,
                }
            )
            messages.append(
                {"role": "tool", "tool_call_id": tool_call["id"], "name": name, "content": output}
            )
    else:
        raise RuntimeError(f"agent did not finish within {max_steps} model calls")

    return {
        "answer": answer,
        "model_used": model_used,
        "usage": asdict(usage),
        "usage_by_call": usage_by_call,
        "tool_calls": calls,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def append_result(path: Path, result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(result, ensure_ascii=False) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("prompt")
    parser.add_argument("--model", required=True, help="NVIDIA NIM tool-capable model ID")
    parser.add_argument("--server", default="http://127.0.0.1:8000")
    parser.add_argument("--nim-base-url", default="https://integrate.api.nvidia.com/v1")
    parser.add_argument("--request-timeout", type=int, default=300, help="NIM request timeout in seconds")
    parser.add_argument("--output", type=Path, default=ROOT / "benchmark/results.jsonl")
    parser.add_argument("--max-steps", type=int, default=12)
    args = parser.parse_args()

    key = os.environ.get("NVIDIA_API_KEY")
    if not key:
        parser.error("set NVIDIA_API_KEY in the environment")
    client = NimClient(
        api_key=key,
        model=args.model,
        base_url=args.nim_base_url,
        timeout=args.request_timeout,
    )
    guide = (ROOT / "llm.md").read_text(encoding="utf-8")

    petite = PetiteTool(args.server, args.url)
    try:
        petite_result = run_agent(
            client,
            messages=[
                {
                    "role": "system",
                    "content": guide
                    + "\n\nUse the petite_browser function for further retrieval. Answer only after finding enough evidence.",
                },
                {
                    "role": "user",
                    "content": f"URL: {args.url}\nTask: {args.prompt}\n\nInitial page map:\n{petite.initial_page}",
                },
            ],
            tools=[PETITE_TOOL],
            executors={"petite_browser": petite.execute},
            max_steps=args.max_steps,
        )
    finally:
        petite.close()
    petite_result["initial_content_characters"] = len(petite.initial_page)

    markdown = asyncio.run(full_page_markdown(args.url))
    baseline_used = False

    def read_full_page(_: dict[str, Any]) -> str:
        nonlocal baseline_used
        if baseline_used:
            return "[tool-error] The full page has already been returned; answer using it."
        baseline_used = True
        return markdown

    baseline_result = run_agent(
        client,
        messages=[
            {
                "role": "system",
                "content": "Use read_full_page to inspect the supplied URL, then answer the user's task concisely from page evidence.",
            },
            {"role": "user", "content": f"URL: {args.url}\nTask: {args.prompt}"},
        ],
        tools=[FULL_PAGE_TOOL],
        executors={"read_full_page": read_full_page},
        max_steps=args.max_steps,
    )
    baseline_result["source_content_characters"] = len(markdown)

    petite_tokens = petite_result["usage"]["total_tokens"]
    baseline_tokens = baseline_result["usage"]["total_tokens"]
    savings = None if baseline_tokens == 0 else round((1 - petite_tokens / baseline_tokens) * 100, 2)
    result = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "url": args.url,
        "prompt": args.prompt,
        "model": args.model,
        "comparison": "petite_browser_vs_full_rendered_markdown",
        "petite_browser": petite_result,
        "full_markdown": baseline_result,
        "token_savings_percent": savings,
    }
    append_result(args.output, result)

    print(f"Petite Browser: {petite_tokens} tokens ({petite_result['usage']['api_calls']} API calls)")
    print(f"Full Markdown:  {baseline_tokens} tokens ({baseline_result['usage']['api_calls']} API calls)")
    print(f"Token savings:  {savings if savings is not None else 'unavailable'}%")
    print(f"\nPetite answer:\n{petite_result['answer']}")
    print(f"\nFull-Markdown answer:\n{baseline_result['answer']}")
    print(f"\nAppended full run data to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
