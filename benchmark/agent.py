#!/usr/bin/env python3
"""Run one OpenRouter tool-calling agent against Petite Browser V2."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmark.compare import PETITE_TOOL, PetiteTool, append_result, run_agent  # noqa: E402
from benchmark.compare_web_search import OpenRouterClient  # noqa: E402


def provider_cost(usage_by_call: list[dict[str, Any]]) -> float | None:
    costs = [item.get("cost") for item in usage_by_call if item.get("cost") is not None]
    return round(sum(float(cost) for cost in costs), 10) if costs else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Initial website URL to open in Petite Browser")
    parser.add_argument("task", help="Task for the agent to complete")
    parser.add_argument("--model", default="openrouter/auto", help="OpenRouter model ID (default: openrouter/auto)")
    parser.add_argument("--server", default="http://127.0.0.1:8000", help="Petite Browser API base URL")
    parser.add_argument("--request-timeout", type=int, default=300, help="Per-request timeout in seconds")
    parser.add_argument("--max-steps", type=int, default=12, help="Maximum model/tool rounds")
    parser.add_argument("--output", type=Path, default=ROOT / "benchmark/agent-results.jsonl")
    args = parser.parse_args()

    if args.max_steps < 1 or args.max_steps > 50:
        parser.error("--max-steps must be between 1 and 50")
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        parser.error("set OPENROUTER_API_KEY in the environment")

    guide = (ROOT / "llm.md").read_text(encoding="utf-8")
    # Keep the operating guide and task in one system message so every model
    # call receives the same compact protocol, while the initial page remains
    # a separate user/tool context item.
    system_prompt = (
        guide
        + "\n\n## Current task\n"
        + args.task
        + "\n\nUse petite_browser for all live-page retrieval. Do not answer until the task is supported by page evidence."
    )
    client = OpenRouterClient(api_key=key, model=args.model, timeout=args.request_timeout)
    petite = PetiteTool(args.server, args.url)
    try:
        agent_result = run_agent(
            client,
            messages=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": f"Open URL: {args.url}\n\nInitial page map:\n{petite.initial_page}",
                },
            ],
            tools=[PETITE_TOOL],
            executors={"petite_browser": petite.execute},
            max_steps=args.max_steps,
        )
    finally:
        petite.close()

    agent_result["initial_content_characters"] = len(petite.initial_page)
    agent_result["provider_cost"] = provider_cost(agent_result["usage_by_call"])
    result = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "url": args.url,
        "task": args.task,
        "model": args.model,
        "runner": "petite_browser_agent",
        "agent": agent_result,
    }
    append_result(args.output, result)

    usage = agent_result["usage"]
    print(f"Model: {args.model}")
    print(f"Tokens: {usage['total_tokens']} (prompt={usage['prompt_tokens']}, completion={usage['completion_tokens']})")
    print(f"API calls: {usage['api_calls']}; tool calls: {len(agent_result['tool_calls'])}")
    print(f"Cost: {agent_result['provider_cost'] if agent_result['provider_cost'] is not None else 'unreported'}")
    print(f"\nAnswer:\n{agent_result['answer']}")
    print(f"\nAppended run data to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
