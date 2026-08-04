#!/usr/bin/env python3
"""Compare Petite Browser with OpenRouter's hosted web-search server tool."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
from typing import Any
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmark.compare import (  # noqa: E402
    PETITE_TOOL,
    PetiteTool,
    Usage,
    append_result,
    http_request,
    run_agent,
)


class OpenRouterClient:
    def __init__(self, *, api_key: str, model: str, timeout: int) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.endpoint = "https://openrouter.ai/api/v1/chat/completions"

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
                "stream": False,
            },
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "HTTP-Referer": "https://github.com/petite-browser/benchmark",
                "X-Title": "Petite Browser token benchmark",
            },
            timeout=self.timeout,
        )
        response = json.loads(raw)
        if not response.get("choices"):
            raise RuntimeError(f"OpenRouter returned no choices: {raw[:1000]}")
        return response


def total_cost(usage_by_call: list[dict[str, Any]]) -> float | None:
    costs = [item.get("cost") for item in usage_by_call if item.get("cost") is not None]
    return round(sum(float(cost) for cost in costs), 10) if costs else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("prompt")
    parser.add_argument("--model", required=True, help="OpenRouter model ID")
    parser.add_argument("--server", default="http://127.0.0.1:8000")
    parser.add_argument("--engine", choices=["auto", "native", "exa", "parallel", "perplexity"], default="auto")
    parser.add_argument("--max-results", type=int, default=5)
    parser.add_argument("--request-timeout", type=int, default=300)
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--output", type=Path, default=ROOT / "benchmark/openrouter-results.jsonl")
    args = parser.parse_args()

    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        parser.error("set OPENROUTER_API_KEY in the environment")
    if not 1 <= args.max_results <= 25:
        parser.error("--max-results must be between 1 and 25")

    client = OpenRouterClient(api_key=key, model=args.model, timeout=args.request_timeout)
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
    petite_result["cost"] = total_cost(petite_result["usage_by_call"])

    hostname = (urlparse(args.url).hostname or "").removeprefix("www.")
    parameters: dict[str, Any] = {
        "engine": args.engine,
        "max_results": args.max_results,
        "max_total_results": args.max_results,
        "max_uses": 2,
    }
    if hostname:
        parameters["allowed_domains"] = [hostname]
    web_tool = {"type": "openrouter:web_search", "parameters": parameters}
    started = time.monotonic()
    web_response = client.complete(
        [
            {
                "role": "system",
                "content": "You must use web search to inspect the supplied URL or its website. Answer concisely from retrieved evidence.",
            },
            {"role": "user", "content": f"URL: {args.url}\nTask: {args.prompt}"},
        ],
        [web_tool],
    )
    web_usage_raw = web_response.get("usage") or {}
    web_usage = Usage()
    web_usage.add(web_usage_raw)
    message = web_response["choices"][0]["message"]
    server_tool_use = web_usage_raw.get("server_tool_use") or {}
    search_requests = int(server_tool_use.get("web_search_requests", 0) or 0)
    web_result = {
        "answer": message.get("content") or "",
        "annotations": message.get("annotations") or [],
        "usage": asdict(web_usage),
        "usage_by_call": [{"call": 1, **web_usage_raw}],
        "web_search_requests": search_requests,
        "search_verified": search_requests > 0,
        "cost": web_usage_raw.get("cost"),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "engine": args.engine,
        "allowed_domain": hostname,
    }

    petite_tokens = petite_result["usage"]["total_tokens"]
    web_tokens = web_result["usage"]["total_tokens"]
    savings = None if web_tokens == 0 else round((1 - petite_tokens / web_tokens) * 100, 2)
    result = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "url": args.url,
        "prompt": args.prompt,
        "model": args.model,
        "comparison": "petite_browser_vs_openrouter_web_search",
        "petite_browser": petite_result,
        "openrouter_web_search": web_result,
        "token_savings_percent": savings,
        "valid": search_requests > 0,
    }
    append_result(args.output, result)

    print(f"Petite Browser: {petite_tokens} tokens; cost={petite_result['cost']}")
    print(f"Web search:     {web_tokens} tokens; cost={web_result['cost']}")
    print(f"Searches used:  {search_requests}")
    print(f"Token savings:  {savings if savings is not None else 'unavailable'}%")
    if search_requests == 0:
        print("WARNING: OpenRouter reported no web search requests; this comparison is invalid.")
    print(f"\nPetite answer:\n{petite_result['answer']}")
    print(f"\nWeb-search answer:\n{web_result['answer']}")
    print(f"\nAppended full run data to {args.output}")
    return 0 if search_requests > 0 else 4


if __name__ == "__main__":
    raise SystemExit(main())
