#!/usr/bin/env python3
"""Compare a Petite Browser agent with the same model given Jina Reader output."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import time
from typing import Any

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
from benchmark.compare_web_search import OpenRouterClient  # noqa: E402


def provider_cost(usage_by_call: list[dict[str, Any]]) -> float | None:
    costs = [item.get("cost") for item in usage_by_call if item.get("cost") is not None]
    return round(sum(float(cost) for cost in costs), 10) if costs else None


def fetch_jina(
    url: str,
    *,
    timeout: int,
    max_chars: int,
    api_key: str | None = None,
) -> tuple[str, str, bool]:
    """Fetch Jina Reader Markdown, applying a recorded safety cap.

    Some source hosts allow Jina's HTTP fetch but reject its HTTPS fetch at a
    Cloudflare layer. Try the HTTPS source first, then retry over HTTP only for
    a 403 response. The Jina API URL that succeeds is returned to the caller.
    """
    source_urls = [url]
    if url.lower().startswith("https://"):
        source_urls.append("http://" + url[8:])
    headers = {
        "Accept": "text/plain",
        "User-Agent": "Mozilla/5.0 (compatible; PetiteBrowserBenchmark/1.0)",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    last_error: RuntimeError | None = None
    for source_url in source_urls:
        jina_url = f"https://r.jina.ai/{source_url}"
        try:
            body, _ = http_request("GET", jina_url, headers=headers, timeout=timeout)
            break
        except RuntimeError as exc:
            last_error = exc
            if source_url != source_urls[-1] and "HTTP 403" in str(exc):
                continue
            raise
    else:
        assert last_error is not None
        raise last_error
    if len(body) <= max_chars:
        return body, jina_url, False
    marker = f"\n\n[truncated by benchmark at {max_chars} characters]"
    return body[: max(0, max_chars - len(marker))] + marker, jina_url, True


def run_jina_control(
    client: OpenRouterClient,
    *,
    guide: str,
    url: str,
    task: str,
    jina_markdown: str,
) -> dict[str, Any]:
    """Ask the same model once using Jina content instead of live tools."""
    started = time.monotonic()
    response = client.complete(
        messages=[
            {
                "role": "system",
                "content": (
                    guide
                    + "\n\n## Current task\n"
                    + task
                    + "\n\nAnswer from the supplied Jina page context. Do not call tools."
                ),
            },
            {
                "role": "user",
                "content": f"URL: {url}\nTask: {task}\n\nJina page context:\n{jina_markdown}",
            },
        ],
        tools=[],
        tool_choice="none",
    )
    raw_usage = response.get("usage") or {}
    usage = Usage()
    usage.add(raw_usage)
    message = response["choices"][0]["message"]
    result: dict[str, Any] = {
        "answer": message.get("content") or "",
        "usage": {
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens,
            "api_calls": usage.api_calls,
        },
        "usage_by_call": [{"call": 1, **raw_usage}],
        "tool_calls": [],
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }
    result["provider_cost"] = provider_cost(result["usage_by_call"])
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Initial website URL")
    parser.add_argument("task", help="Task for both model calls")
    parser.add_argument("--model", default="openrouter/auto", help="OpenRouter model ID")
    parser.add_argument("--server", default="http://127.0.0.1:8000", help="Petite Browser API base URL")
    parser.add_argument("--request-timeout", type=int, default=300, help="OpenRouter request timeout in seconds")
    parser.add_argument("--jina-timeout", type=int, default=120, help="Jina Reader request timeout in seconds")
    parser.add_argument("--max-jina-chars", type=int, default=120_000, help="Maximum Jina context characters")
    parser.add_argument("--max-steps", type=int, default=12, help="Maximum Petite Browser model/tool rounds")
    parser.add_argument("--output", type=Path, default=ROOT / "benchmark/compare-agent-results.jsonl")
    args = parser.parse_args()

    if args.max_steps < 1 or args.max_steps > 50:
        parser.error("--max-steps must be between 1 and 50")
    if args.max_jina_chars < 1:
        parser.error("--max-jina-chars must be positive")
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        parser.error("set OPENROUTER_API_KEY in the environment")
    jina_key = os.environ.get("JINA_API_KEY")
    if not jina_key:
        parser.error("set JINA_API_KEY in the environment")

    guide = (ROOT / "llm.md").read_text(encoding="utf-8")
    try:
        jina_markdown, jina_url, jina_truncated = fetch_jina(
            args.url,
            timeout=args.jina_timeout,
            max_chars=args.max_jina_chars,
            api_key=jina_key,
        )
    except RuntimeError as exc:
        raise SystemExit(f"Jina Reader request failed: {exc}") from exc
    client = OpenRouterClient(api_key=key, model=args.model, timeout=args.request_timeout)

    try:
        petite = PetiteTool(args.server, args.url)
    except RuntimeError as exc:
        raise SystemExit(f"Petite Browser session failed: {exc}") from exc
    try:
        try:
            petite_result = run_agent(
                client,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            guide
                            + "\n\n## Current task\n"
                            + args.task
                            + "\n\nUse petite_browser for live-page retrieval. Do not answer until the task is supported by page evidence."
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"Open URL: {args.url}\n\nInitial page map:\n{petite.initial_page}",
                    },
                ],
                tools=[PETITE_TOOL],
                executors={"petite_browser": petite.execute},
                max_steps=args.max_steps,
            )
        except RuntimeError as exc:
            raise SystemExit(f"OpenRouter request during Petite run failed: {exc}") from exc
    finally:
        petite.close()
    petite_result["initial_content_characters"] = len(petite.initial_page)
    petite_result["provider_cost"] = provider_cost(petite_result["usage_by_call"])

    try:
        jina_result = run_jina_control(
            client,
            guide=guide,
            url=args.url,
            task=args.task,
            jina_markdown=jina_markdown,
        )
    except RuntimeError as exc:
        raise SystemExit(f"OpenRouter request for Jina control failed: {exc}") from exc
    petite_tokens = petite_result["usage"]["total_tokens"]
    jina_tokens = jina_result["usage"]["total_tokens"]
    savings = None if jina_tokens == 0 else round((1 - petite_tokens / jina_tokens) * 100, 2)
    result = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "url": args.url,
        "task": args.task,
        "model": args.model,
        "comparison": "petite_browser_vs_jina_reader_context",
        "jina_url": jina_url,
        "jina_context_characters": len(jina_markdown),
        "jina_context_truncated": jina_truncated,
        "petite_browser": petite_result,
        "jina_context": jina_result,
        "token_savings_percent": savings,
    }
    append_result(args.output, result)

    petite_cost = petite_result["provider_cost"]
    jina_cost = jina_result["provider_cost"]
    print(f"Petite Browser: {petite_tokens} tokens; cost={petite_cost if petite_cost is not None else 'unreported'}")
    print(f"Jina context:   {jina_tokens} tokens; cost={jina_cost if jina_cost is not None else 'unreported'}")
    print(f"Token savings:  {savings if savings is not None else 'unavailable'}%")
    print(f"\nPetite answer:\n{petite_result['answer']}")
    print(f"\nJina-context answer:\n{jina_result['answer']}")
    print(f"\nAppended full run data to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
