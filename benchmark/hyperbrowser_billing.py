#!/usr/bin/env python3
"""Collect Hyperbrowser session billing for local benchmark runs.

Hyperbrowser's session endpoint exposes ``creditsUsed`` but not managed-model
token usage. This script aggregates only the sessions referenced by local
benchmark JSON files; it does not pretend to be an account-wide invoice.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUN_DIR = ROOT / "benchmark/task-runs/comparison-01/hyperbrowser-managed"
DEFAULT_RATE = 0.001
DEFAULT_AGENT_STEP_CREDITS = 20.0


def _request(path: str, api_key: str, timeout: int) -> tuple[int, Any]:
    request = Request(
        f"https://api.hyperbrowser.ai/api/{path.lstrip('/')}",
        headers={"x-api-key": api_key, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
            try:
                return response.status, json.loads(body)
            except json.JSONDecodeError:
                return response.status, {"raw": body[:2000]}
    except HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        try:
            detail: Any = json.loads(body)
        except json.JSONDecodeError:
            detail = body[:2000]
        return error.code, {"error": detail}
    except URLError as error:
        return 0, {"error": str(error.reason)}


def _run_date(payload: dict[str, Any]) -> str:
    value = str(payload.get("timestamp") or "")
    return value[:10]


def _sessions(run_dir: Path, requested_date: str | None) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in sorted(run_dir.glob("*.json")):
        if path.name in {"summary.json", "billing.json"}:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if requested_date and _run_date(payload) != requested_date:
            continue
        task = payload.get("task") or {}
        envelope = (payload.get("arms") or {}).get("hyperbrowser") or {}
        result = envelope.get("result") or {}
        session_id = str(result.get("hyperbrowser_session_id") or "").strip()
        if not session_id or session_id in seen:
            continue
        seen.add(session_id)
        sessions.append({
            "task_id": task.get("id") or path.stem,
            "source_file": str(path),
            "timestamp": payload.get("timestamp"),
            "session_id": session_id,
            "agent_steps": int(result.get("hyperbrowser_steps") or 0),
        })
    return sessions


def _number(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "## Hyperbrowser billing snapshot",
        "",
        f"Date filter: `{report['date']}`",
        f"Sessions found: **{report['sessions_found']}**; fetched: **{report['sessions_fetched']}**",
        "",
        "Hyperbrowser exposes session `creditsUsed`, not managed-model token usage. "
        f"The local estimate uses `${report['credit_rate_usd']:.6f}` per credit and "
        f"`{report['agent_step_credits']:.2f}` credits per managed Browser-Use step; verify the final amount in the Hyperbrowser dashboard. "
        "This is session-level benchmark usage, not an account-wide invoice.",
        "",
        "| Task | Session | Status | Steps | Session credits | Agent credits | Estimated cost |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for item in report["sessions"]:
        credits = item.get("credits_used")
        estimate = item.get("estimated_cost_usd")
        lines.append("| " + " | ".join([
            str(item["task_id"]),
            str(item["session_id"]),
            str(item["http_status"]),
            str(item.get("agent_steps") or 0),
            "—" if credits is None else f"{credits:.6f}",
            f"{item.get('agent_credits', 0):.6f}",
            "—" if estimate is None else f"${estimate:.6f}",
        ]) + " |")
    lines.extend([
        "",
        f"**Session credits:** {report['total_session_credits']:.6f}" if report["total_session_credits"] is not None else "**Session credits:** —",
        f"**Agent-step credits:** {report['total_agent_credits']:.6f}",
        f"**Total credits:** {report['total_credits']:.6f}" if report["total_credits"] is not None else "**Total credits:** —",
        f"**Estimated provider cost:** ${report['estimated_cost_usd']:.6f}" if report["estimated_cost_usd"] is not None else "**Estimated provider cost:** —",
    ])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR, help="Hyperbrowser batch result directory")
    parser.add_argument("--date", default=date.today().isoformat(), help="UTC/local run date filter (YYYY-MM-DD); use --all to disable")
    parser.add_argument("--all", action="store_true", help="Include all sessions in --run-dir")
    parser.add_argument("--output", type=Path, help="JSON output path (default: <run-dir>/billing.json)")
    parser.add_argument("--markdown", type=Path, help="Markdown output path (default: <run-dir>/billing.md)")
    parser.add_argument("--credit-rate-usd", type=float, default=float(os.environ.get("HYPERBROWSER_CREDIT_USD", DEFAULT_RATE)), help="USD estimate per Hyperbrowser credit")
    parser.add_argument("--agent-step-credits", type=float, default=float(os.environ.get("HYPERBROWSER_AGENT_STEP_CREDITS", DEFAULT_AGENT_STEP_CREDITS)), help="Credits charged per managed Browser-Use step")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    api_key = os.environ.get("HYPERBROWSER_API_KEY", "").strip()
    if not api_key:
        parser.error("set HYPERBROWSER_API_KEY in the environment")
    if not args.run_dir.is_dir():
        parser.error(f"run directory does not exist: {args.run_dir}")
    if args.credit_rate_usd < 0 or args.agent_step_credits < 0:
        parser.error("credit rates cannot be negative")

    date_filter = None if args.all else args.date
    sessions = _sessions(args.run_dir, date_filter)
    records: list[dict[str, Any]] = []
    for item in sessions:
        status, body = _request(f"session/{item['session_id']}", api_key, args.timeout)
        credits = _number(body.get("creditsUsed")) if isinstance(body, dict) else None
        agent_credits = float(item.get("agent_steps") or 0) * args.agent_step_credits
        total_credits = None if credits is None else credits + agent_credits
        records.append({
            **item,
            "http_status": status,
            "credits_used": credits,
            "agent_credits": agent_credits,
            "total_credits": total_credits,
            "estimated_cost_usd": None if total_credits is None else total_credits * args.credit_rate_usd,
            "billing_response": body,
        })
    session_values = [item["credits_used"] for item in records if item["credits_used"] is not None]
    total_session_credits = sum(session_values) if session_values else None
    total_agent_credits = sum(item["agent_credits"] for item in records)
    total_credits = None if total_session_credits is None else total_session_credits + total_agent_credits
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "date": date_filter or "all",
        "run_dir": str(args.run_dir),
        "sessions_found": len(sessions),
        "sessions_fetched": sum(1 for item in records if item["http_status"] == 200),
        "credit_rate_usd": args.credit_rate_usd,
        "agent_step_credits": args.agent_step_credits,
        "total_session_credits": total_session_credits,
        "total_agent_credits": total_agent_credits,
        "total_credits": total_credits,
        "estimated_cost_usd": None if total_credits is None else total_credits * args.credit_rate_usd,
        "sessions": records,
        "note": "Session-level creditsUsed plus managed Browser-Use step credits; managed-model token usage and account-wide invoice are not exposed by this endpoint.",
    }
    output = args.output or args.run_dir / "billing.json"
    markdown_path = args.markdown or args.run_dir / "billing.md"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    markdown_path.write_text(_markdown(report), encoding="utf-8")
    print(_markdown(report), end="")
    print(f"Saved JSON: {output}", file=sys.stderr)
    print(f"Saved Markdown: {markdown_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
