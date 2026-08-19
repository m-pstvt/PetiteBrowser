#!/usr/bin/env python3
"""Re-score saved batch results without rerunning browsers or models."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmark.task_eval import evaluate_answer, judge_with_llm, load_tasks  # noqa: E402


def evaluate_run(
    run_dir: Path,
    *,
    tasks_path: Path | None = None,
    arms: set[str] | None = None,
    use_judge: bool = False,
    judge_model: str = "openrouter/auto",
    judge_key: str = "",
    judge_timeout: int = 300,
) -> dict[str, Any]:
    task_overrides = {}
    if tasks_path:
        task_overrides = {task["id"]: task for task in load_tasks(tasks_path)}
    records: list[dict[str, Any]] = []
    aggregate: dict[str, dict[str, Any]] = {}
    for path in sorted(run_dir.glob("*.json")):
        if path.name == "summary.json":
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        embedded_task = payload.get("task") or {}
        task_id = embedded_task.get("id") or path.stem
        task = task_overrides.get(task_id, embedded_task)
        for arm, envelope in (payload.get("arms") or {}).items():
            if arms and arm not in arms:
                continue
            result = envelope.get("result") or {}
            record: dict[str, Any] = {
                "task_id": task_id,
                "arm": arm,
                "model": result.get("model_used") or payload.get("model") or "",
                "file": str(path),
                "status": envelope.get("status", "unknown"),
            }
            stats = aggregate.setdefault(arm, {
                "attempts": 0, "completed": 0, "passed": 0,
                "scores": [], "model_tokens": 0, "api_calls": 0,
                "reported_cost": 0.0, "cost_reports": 0, "errors": 0,
            })
            stats["attempts"] += 1
            if envelope.get("status") != "done":
                stats["errors"] += 1
                record["failure_class"] = envelope.get("failure_class")
                record["error"] = envelope.get("error")
                records.append(record)
                continue
            stats["completed"] += 1
            answer = str(result.get("answer") or "")
            record["answer"] = answer
            record["tools"] = _tool_count(result)
            usage = result.get("usage") or {}
            record["tokens"] = int(usage.get("total_tokens") or 0)
            record["cost"] = _reported_cost(result)
            score = evaluate_answer(task, answer)
            record["deterministic_judge"] = score
            if score.get("score") is not None:
                stats["scores"].append(float(score["score"]))
            if score.get("passed") is True:
                stats["passed"] += 1
            stats["model_tokens"] += int(usage.get("total_tokens") or 0)
            stats["api_calls"] += int(usage.get("api_calls") or 0)
            if result.get("cost") is not None:
                stats["reported_cost"] += float(result["cost"])
                stats["cost_reports"] += 1
            if use_judge and answer.strip():
                record["llm_judge"] = judge_with_llm(
                    task, answer, api_key=judge_key, model=judge_model, timeout=judge_timeout,
                )
            records.append(record)

    for stats in aggregate.values():
        scores = stats.pop("scores")
        stats["mean_score"] = round(sum(scores) / len(scores), 4) if scores else None
        stats["reported_cost"] = round(stats["reported_cost"], 10) if stats["cost_reports"] else None
    return {
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "run_dir": str(run_dir),
        "tasks_file": str(tasks_path) if tasks_path else None,
        "llm_judge": use_judge,
        "judge_model": judge_model if use_judge else None,
        "aggregate": aggregate,
        "records": records,
    }


def _tool_count(result: dict[str, Any]) -> int | str:
    calls = result.get("tool_calls")
    if isinstance(calls, list):
        return len(calls)
    for key in ("server_tool_requests", "hyperbrowser_steps", "jina_pages"):
        if result.get(key) is not None:
            return result[key]
    return "—"


def _reported_cost(result: dict[str, Any]) -> str:
    cost = result.get("cost")
    if cost is None:
        cost = result.get("hyperbrowser_cost_usd")
    return "unreported" if cost is None else f"${float(cost):.6f}"


def _short_output(value: Any, limit: int = 96) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _print_table(report: dict[str, Any]) -> None:
    headers = ("TASK", "ARM", "MODEL", "TOKENS", "COST", "TOOLS", "SCORE", "ANSWER")
    rows: list[tuple[str, str, str, str, str, str, str, str]] = []
    for record in report["records"]:
        score = record.get("deterministic_judge") or {}
        if record.get("status") != "done":
            output = record.get("error") or record.get("failure_class") or record.get("status", "error")
            score_text = "error"
        else:
            result = score.get("score")
            output = record.get("answer", "")
            score_text = "n/a" if result is None else f"{float(result) * 100:.1f}%"
        rows.append((
            str(record.get("task_id", "")),
            str(record.get("arm", "")),
            str(record.get("model", "")),
            str(record.get("tokens", "—")),
            str(record.get("cost", "unreported")),
            str(record.get("tools", "—")),
            score_text,
            _short_output(output),
        ))
    widths = [max(len(headers[i]), *(len(row[i]) for row in rows)) if rows else len(headers[i]) for i in range(len(headers))]
    print("  ".join(headers[i].ljust(widths[i]) for i in range(len(headers))))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print("  ".join(row[i].ljust(widths[i]) for i in range(len(headers))))


def _print_summary(report: dict[str, Any]) -> None:
    for arm, stats in report["aggregate"].items():
        score = "n/a" if stats["mean_score"] is None else f"{stats['mean_score'] * 100:.1f}%"
        print(f"- {arm}: passed={stats['passed']}/{stats['completed']}; mean score={score}; tokens={stats['model_tokens']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="Saved directory produced by benchmark/batch.py")
    parser.add_argument("--tasks", type=Path, help="Use current rubrics instead of embedded task definitions")
    parser.add_argument("--arms", nargs="*", help="Only evaluate these arms")
    parser.add_argument("--llm-judge", action="store_true", help="Run the optional judge on saved answers")
    parser.add_argument("--judge-model", default=os.environ.get("OPENROUTER_JUDGE_MODEL", "openrouter/auto"))
    parser.add_argument("--judge-timeout", type=int, default=300)
    parser.add_argument("--output", type=Path, help="Evaluation JSON path (default: run_dir/evaluation.json)")
    parser.add_argument("--summary", action="store_true", help="Show aggregate pass/score/token totals instead of the result table")
    args = parser.parse_args()
    if not args.run_dir.is_dir():
        parser.error(f"run directory does not exist: {args.run_dir}")
    key = os.environ.get("OPENROUTER_API_KEY", "") if args.llm_judge else ""
    if args.llm_judge and not key:
        parser.error("set OPENROUTER_API_KEY before using --llm-judge")
    try:
        report = evaluate_run(
            args.run_dir, tasks_path=args.tasks,
            arms=set(args.arms) if args.arms else None,
            use_judge=args.llm_judge, judge_model=args.judge_model,
            judge_key=key, judge_timeout=args.judge_timeout,
        )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    output = args.output or args.run_dir / "evaluation.json"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(f"Evaluated {len(report['records'])} arm result(s)")
    if args.summary:
        _print_summary(report)
    else:
        _print_table(report)
    print(f"Report: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
