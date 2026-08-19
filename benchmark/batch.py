#!/usr/bin/env python3
"""Run the saved demo tasks against selected comparison arms.

The default score is deterministic and rubric-based. Add ``--llm-judge`` only
when a second, model-based opinion is useful; its usage is recorded separately.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmark.task_eval import evaluate_answer, judge_with_llm, load_tasks, select_tasks  # noqa: E402
from benchmark.test_page import (  # noqa: E402
    RunRequest,
    _hyperbrowser_arm,
    _jina_arm,
    _petite_arm,
    _web_search_arm,
)

ARM_FUNCTIONS: dict[str, Callable[..., dict[str, Any]]] = {
    "petite": _petite_arm,
    "jina": _jina_arm,
    "web_search": _web_search_arm,
    "hyperbrowser": _hyperbrowser_arm,
}


def _render_task_prompt(prompt: str) -> str:
    """Expand runtime placeholders used by date-sensitive benchmark tasks."""
    return str(prompt).replace("{SystemDate}", date.today().isoformat())


def _failure_class(error: Exception) -> str:
    message = str(error).casefold()
    if any(word in message for word in ("captcha", "cloudflare", "blocked", "access denied", "bot")):
        return "blocked"
    if any(word in message for word in ("timeout", "timed out", "unavailable", "connection")):
        return "unavailable"
    return "error"


def _status(task_id: str, arm: str, message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] [{task_id}] [{arm}] {message}", flush=True)


def _run_task(
    task: dict[str, Any],
    *,
    arms: list[str],
    request: RunRequest,
    use_judge: bool,
    judge_model: str,
    judge_key: str,
    timeout: int,
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for arm in arms:
        function = ARM_FUNCTIONS[arm]
        _status(task["id"], arm, "starting")
        started = time.monotonic()
        try:
            result = function(request, lambda message, arm=arm: _status(task["id"], arm, message))
            answer = str(result.get("answer") or "")
            result["deterministic_judge"] = evaluate_answer(task, answer)
            if use_judge and answer.strip():
                _status(task["id"], arm, f"LLM judge: {judge_model}")
                result["llm_judge"] = judge_with_llm(
                    task, answer, api_key=judge_key, model=judge_model, timeout=timeout,
                )
            results[arm] = {"status": "done", "result": result}
            _status(task["id"], arm, "complete")
        except Exception as error:
            results[arm] = {
                "status": "error",
                "failure_class": _failure_class(error),
                "error": f"{type(error).__name__}: {error}",
                "elapsed_seconds": round(time.monotonic() - started, 3),
            }
            _status(task["id"], arm, f"{results[arm]['failure_class']}: {error}")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, default=ROOT / "benchmark/tasks/demo.json")
    parser.add_argument("--ids", nargs="*", help="Task IDs; omit to run all tasks")
    parser.add_argument(
        "--arms", nargs="+", choices=sorted(ARM_FUNCTIONS), default=["petite"],
        help="Comparison arms to run (default: petite)",
    )
    parser.add_argument("--model", default=os.environ.get("OPENROUTER_MODEL", "openrouter/auto"))
    parser.add_argument("--server", default=os.environ.get("PETITE_SERVER", "http://127.0.0.1:8000"))
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--request-timeout", type=int, default=300)
    parser.add_argument("--output-dir", type=Path, help="Directory for per-task JSON and summary")
    parser.add_argument("--resume", action="store_true", help="Skip task files already present in output-dir")
    parser.add_argument("--llm-judge", action="store_true", help="Also ask an LLM to judge each completed answer")
    parser.add_argument("--judge-model", default=os.environ.get("OPENROUTER_JUDGE_MODEL", "openrouter/auto"))
    parser.add_argument("--judge-timeout", type=int, default=300)
    args = parser.parse_args()

    if not 1 <= args.max_steps <= 50:
        parser.error("--max-steps must be between 1 and 50")
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        parser.error("set OPENROUTER_API_KEY in the environment")
    if args.llm_judge and not api_key:
        parser.error("--llm-judge requires OPENROUTER_API_KEY")
    try:
        tasks = select_tasks(load_tasks(args.tasks), args.ids)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))

    run_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = args.output_dir or ROOT / "benchmark/task-runs" / run_stamp
    output_dir.mkdir(parents=True, exist_ok=True)
    request = RunRequest(
        url="https://example.com",
        prompt="batch task",
        model=args.model,
        petite="petite" in args.arms,
        jina="jina" in args.arms,
        web_search="web_search" in args.arms,
        hyperbrowser="hyperbrowser" in args.arms,
        petite_server=args.server,
        max_steps=args.max_steps,
        openrouter_api_key=api_key,
        jina_api_key=os.environ.get("JINA_API_KEY", ""),
        hyperbrowser_api_key=os.environ.get("HYPERBROWSER_API_KEY", ""),
        hyperbrowser_model=os.environ.get("HYPERBROWSER_MODEL", "gemini-2.5-flash"),
    )
    summary: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "tasks_file": str(args.tasks),
        "task_ids": [task["id"] for task in tasks],
        "arms": args.arms,
        "model": args.model,
        "llm_judge": args.llm_judge,
        "judge_model": args.judge_model if args.llm_judge else None,
        "results": {},
    }

    for task in tasks:
        task_path = output_dir / f"{task['id']}.json"
        if args.resume and task_path.exists():
            print(f"[{task['id']}] skipped (already exists)", flush=True)
            summary["results"][task["id"]] = {"status": "skipped", "file": str(task_path)}
            continue
        task_for_run = {**task, "prompt": _render_task_prompt(task["prompt"])}
        request.url = task_for_run["url"]
        request.prompt = task_for_run["prompt"]
        arm_results = _run_task(
            task_for_run, arms=args.arms, request=request,
            use_judge=args.llm_judge, judge_model=args.judge_model,
            judge_key=api_key, timeout=args.judge_timeout,
        )
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "task": task_for_run,
            "model": args.model,
            "arms": arm_results,
        }
        task_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        summary["results"][task["id"]] = {"status": "done", "file": str(task_path)}

    summary_path = output_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    print(f"\nSaved batch results: {output_dir}")
    print(f"Summary: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
