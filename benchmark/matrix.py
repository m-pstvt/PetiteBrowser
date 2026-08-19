#!/usr/bin/env python3
"""Run and report the small, reproducible three-arm comparison matrix.

The controlled arms are Petite Browser and Jina Reader, each run with the
same OpenRouter model. Hyperbrowser is run once because its managed agent
model is selected by the provider rather than by this benchmark.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TASKS = ROOT / "benchmark/tasks/demo.json"
DEFAULT_IDS = [
    "stonehenge-facts",
    "inspector-teeth-government",
    "salman-khan-profile",
    "ffmpeg-synopsis",
    "birmingham-profile",
]
DEFAULT_MODELS = [
    "~google/gemini-flash-latest",
    "z-ai/glm-5.3",
    "openai/gpt-5.6-luna",
]


def _slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower() or "model"


def _default_root() -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return ROOT / "benchmark/task-runs" / f"comparison-{stamp}"


def _batch_command(
    *,
    tasks: Path,
    ids: list[str],
    arms: list[str],
    model: str,
    output: Path,
    args: argparse.Namespace,
) -> list[str]:
    command = [
        sys.executable,
        str(Path(__file__).with_name("batch.py")),
        "--tasks", str(tasks),
        "--ids", *ids,
        "--arms", *arms,
        "--model", model,
        "--output-dir", str(output),
        "--max-steps", str(args.max_steps),
        "--request-timeout", str(args.request_timeout),
        "--server", args.server,
    ]
    if args.resume:
        command.append("--resume")
    return command


def run_matrix(args: argparse.Namespace) -> int:
    if not args.models:
        raise SystemExit("at least one --model is required")
    root = args.output_dir or _default_root()
    root.mkdir(parents=True, exist_ok=True)
    runs: list[dict[str, Any]] = []

    for model in args.models:
        for arm in ("petite", "jina"):
            run_dir = root / f"{arm}-{_slug(model)}"
            command = _batch_command(
                tasks=args.tasks, ids=args.ids, arms=[arm], model=model,
                output=run_dir, args=args,
            )
            print(f"\n=== {arm} / {model} ===", flush=True)
            completed = subprocess.run(command, cwd=ROOT)
            if completed.returncode:
                print(f"Run failed (exit {completed.returncode}); continuing", file=sys.stderr)
            runs.append({"arm": arm, "model": model, "directory": str(run_dir), "exit_code": completed.returncode})

    if not args.skip_hyperbrowser:
        run_dir = root / "hyperbrowser-managed"
        # The model value is metadata only for this arm. The actual model is
        # HYPERBROWSER_MODEL (or the provider default) inside batch.py.
        command = _batch_command(
            tasks=args.tasks, ids=args.ids, arms=["hyperbrowser"],
            model=args.models[0], output=run_dir, args=args,
        )
        print("\n=== hyperbrowser / managed model ===", flush=True)
        completed = subprocess.run(command, cwd=ROOT)
        if completed.returncode:
            print(f"Run failed (exit {completed.returncode}); continuing", file=sys.stderr)
        runs.append({"arm": "hyperbrowser", "model": "managed", "directory": str(run_dir), "exit_code": completed.returncode})

    manifest_path = root / "matrix.json"
    existing: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
    previous_runs = existing.get("runs") or []
    # A model rerun reuses the same slugged directory; replace that entry rather
    # than leaving duplicate manifest rows behind.
    run_map = {(item.get("arm"), item.get("directory")): item for item in previous_runs}
    run_map.update({(item.get("arm"), item.get("directory")): item for item in runs})
    previous_models = existing.get("models") or []
    merged_models: list[str] = []
    for model in [*previous_models, *args.models]:
        normalized = str(model).lstrip("~")
        equivalent = next((index for index, value in enumerate(merged_models) if value.lstrip("~") == normalized), None)
        if equivalent is None:
            merged_models.append(str(model))
        else:
            # Prefer the newest spelling, e.g. the provider-routed ~google ID.
            merged_models[equivalent] = str(model)
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "tasks": str(args.tasks),
        "task_ids": args.ids or existing.get("task_ids") or DEFAULT_IDS,
        "models": merged_models,
        "hyperbrowser_once": bool(existing.get("hyperbrowser_once")) or not args.skip_hyperbrowser,
        "runs": list(run_map.values()),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nMatrix runs: {root}\nManifest: {manifest_path}")
    return 0


def _load_records(run_dir: Path) -> list[dict[str, Any]]:
    """Read completed batch envelopes and normalize them for the report."""
    # The billing collector can be run after a task finishes. Its session
    # endpoint contains final credits, which are more reliable than the
    # provisional value captured immediately after task completion.
    billing_by_task: dict[str, dict[str, Any]] = {}
    billing_path = run_dir / "hyperbrowser-managed" / "billing.json"
    if billing_path.exists():
        try:
            billing = json.loads(billing_path.read_text(encoding="utf-8"))
            billing_by_task = {
                str(item.get("task_id")): item
                for item in billing.get("sessions") or []
                if item.get("task_id")
            }
        except (OSError, json.JSONDecodeError):
            billing_by_task = {}
    records: list[dict[str, Any]] = []
    for path in sorted(run_dir.rglob("*.json")):
        if path.name in {"summary.json", "evaluation.json", "matrix.json"}:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        task = payload.get("task") or {}
        task_id = str(task.get("id") or path.stem)
        for arm, envelope in (payload.get("arms") or {}).items():
            result = envelope.get("result") or {}
            usage = result.get("usage") or {}
            cost = result.get("cost")
            if cost is None:
                cost = result.get("hyperbrowser_cost_usd")
            model = result.get("model_used") or payload.get("model") or ""
            if arm == "hyperbrowser":
                model = result.get("model_used") or "managed model"
                billing = billing_by_task.get(task_id) or {}
                if billing.get("estimated_cost_usd") is not None:
                    cost = billing["estimated_cost_usd"]
            score = (result.get("deterministic_judge") or {}).get("score")
            records.append({
                "task_id": task_id,
                "arm": arm,
                "model": str(model),
                "requested_model": str(payload.get("model") or model),
                "status": envelope.get("status", "unknown"),
                "answer": " ".join(str(result.get("answer") or "").split()),
                "tokens": usage.get("total_tokens"),
                "cost": cost,
                "tools": result.get("tool_call_count") or result.get("hyperbrowser_steps") or len(result.get("tool_calls") or []),
                "score": score,
                "error": envelope.get("error") or envelope.get("failure_class"),
            })
    return records


def _short(value: Any, limit: int = 110) -> str:
    text = " ".join(str(value or "").split()).replace("|", "\\|")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _fmt_tokens(value: Any) -> str:
    if value in (None, "", 0):
        return "—"
    return f"{int(value):,}"


def _fmt_cost(value: Any) -> str:
    if value in (None, "", "unreported"):
        return "—"
    try:
        return f"${float(value):.6f}"
    except (TypeError, ValueError):
        return _short(value, 20)


def _fmt_score(value: Any, status: str) -> str:
    if status != "done":
        return "error"
    if value is None:
        return "n/a"
    return f"{float(value) * 100:.0f}%"


def report_matrix(args: argparse.Namespace) -> int:
    root = args.root
    records = _load_records(root)
    if not records:
        raise SystemExit(f"no task JSON results found under {root}")
    manifest: dict[str, Any] = {}
    manifest_path = root / "matrix.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            manifest = {}
    by_task: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_task.setdefault(record["task_id"], []).append(record)
    task_order = args.ids or manifest.get("task_ids") or DEFAULT_IDS
    models = args.models or manifest.get("models") or DEFAULT_MODELS
    records_by_key = {(r["task_id"], r["arm"], r["requested_model"]): r for r in records}

    lines = [
        "# Petite Browser comparison matrix",
        "",
        f"Run root: `{root}`",
        "",
        "Each cell is `answer · score · tokens · cost · tools`; `—` means the arm did not return a result. Hyperbrowser is a single provider-managed-model baseline, not repeated per OpenRouter model. Its cost is a credits-based estimate; managed-model tokens are unreported.",
        "",
        "## Aggregate grid",
        "",
        "| Arm / model | Completed | Passed | Mean score | Tokens | Cost | Avg tools |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    aggregate_columns: list[tuple[str, str]] = [("petite", model) for model in models]
    aggregate_columns += [("jina", model) for model in models]
    aggregate_columns.append(("hyperbrowser", "managed model"))
    for arm, model in aggregate_columns:
        group = [r for r in records if r["arm"] == arm and (arm == "hyperbrowser" or r["requested_model"] == model)]
        completed = [r for r in group if r["status"] == "done"]
        scored = [r for r in completed if r.get("score") is not None]
        tokens = [r["tokens"] for r in completed if isinstance(r.get("tokens"), (int, float))]
        costs = [r["cost"] for r in completed if isinstance(r.get("cost"), (int, float))]
        tools = [r["tools"] for r in completed if isinstance(r.get("tools"), (int, float))]
        mean = sum(float(r["score"]) for r in scored) / len(scored) if scored else None
        cost = sum(float(value) for value in costs) if costs else None
        avg_tools = sum(float(value) for value in tools) / len(tools) if tools else None
        label = f"{arm.title()} / {model}"
        lines.append("| " + " | ".join([
            label, str(len(completed)), f"{sum(1 for r in scored if r['score'] == 1.0)}/{len(group)}",
            "—" if mean is None else f"{mean * 100:.1f}%", _fmt_tokens(sum(tokens) if tokens else None),
            _fmt_cost(cost), "—" if avg_tools is None else f"{avg_tools:.1f}",
        ]) + " |")
    lines.append("")
    lines.append("## Task matrix")
    lines.append("")
    columns: list[tuple[str, str, str]] = []
    for model in models:
        columns.extend([("petite", model, f"Petite / {_short(model, 28)}"), ("jina", model, f"Jina / {_short(model, 28)}")])
    columns.append(("hyperbrowser", "managed model", "Hyperbrowser / managed"))
    lines.append("| Task | " + " | ".join(label for _, _, label in columns) + " |")
    lines.append("|---|" + "|".join("---" for _ in columns) + "|")
    for task_id in task_order:
        cells = []
        for arm, model, _ in columns:
            record = records_by_key.get((task_id, arm, model))
            if record is None and arm == "hyperbrowser":
                record = next((r for r in by_task.get(task_id, []) if r["arm"] == arm), None)
            if not record:
                cells.append("—")
                continue
            if record["status"] != "done":
                cells.append(f"error: {_short(record.get('error'), 50)}")
                continue
            cells.append(_short(record["answer"], args.answer_chars) + "<br>" +
                         f"{_fmt_score(record['score'], record['status'])} · {_fmt_tokens(record['tokens'])} tok · {_fmt_cost(record['cost'])} · {record['tools'] or 0} tools")
        lines.append("| " + task_id + " | " + " | ".join(cells) + " |")

    lines.extend(["", "## Normalized result rows", "", "| Task | Arm | Model | Score | Tokens | Cost | Tools | Answer |", "|---|---|---|---:|---:|---:|---:|---|"])
    for record in records:
        lines.append("| " + " | ".join([
            record["task_id"], record["arm"], _short(record["model"], 32),
            _fmt_score(record["score"], record["status"]), _fmt_tokens(record["tokens"]),
            _fmt_cost(record["cost"]), str(record["tools"] or "—"), _short(record.get("answer") or record.get("error"), args.answer_chars),
        ]) + " |")
    markdown = "\n".join(lines) + "\n"
    output = args.output or root / "comparison.md"
    output.write_text(markdown, encoding="utf-8")
    print(markdown, end="")
    print(f"\nSaved comparison: {output}", file=sys.stderr)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run Petite/Jina for each model and Hyperbrowser once")
    run.add_argument("--tasks", type=Path, default=DEFAULT_TASKS)
    run.add_argument("--ids", nargs="+", default=DEFAULT_IDS)
    run.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    run.add_argument("--output-dir", type=Path)
    run.add_argument("--server", default="http://127.0.0.1:8000")
    run.add_argument("--max-steps", type=int, default=12)
    run.add_argument("--request-timeout", type=int, default=300)
    run.add_argument("--resume", action="store_true")
    run.add_argument("--skip-hyperbrowser", action="store_true")
    run.set_defaults(func=run_matrix)
    report = sub.add_parser("report", help="emit a README-ready Markdown matrix")
    report.add_argument("root", type=Path)
    report.add_argument("--ids", nargs="+")
    report.add_argument("--models", nargs="+")
    report.add_argument("--answer-chars", type=int, default=110)
    report.add_argument("--output", type=Path)
    report.set_defaults(func=report_matrix)
    args = parser.parse_args()
    if args.command == "report" and not args.root.is_dir():
        parser.error(f"run root does not exist: {args.root}")
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
