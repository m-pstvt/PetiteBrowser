"""Deterministic task scoring with an optional, explicitly requested LLM judge."""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import Any


def normalize_text(value: Any) -> str:
    """Normalize model prose for robust, deterministic phrase matching."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = text.replace("_", " ")
    text = re.sub(r"[^\w\s]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def _matches(answer: str, alias: str) -> bool:
    needle = normalize_text(alias)
    if not needle:
        return False
    # Word-normalized substring matching accepts harmless phrasing changes,
    # while avoiding punctuation and case differences.
    return needle in answer


def load_tasks(path: str | Path) -> list[dict[str, Any]]:
    source = Path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    tasks = payload.get("tasks") if isinstance(payload, dict) else payload
    if not isinstance(tasks, list):
        raise ValueError(f"{source} must contain a task list or {{\"tasks\": [...]}}")
    result: list[dict[str, Any]] = []
    for task in tasks:
        if not isinstance(task, dict) or not task.get("id") or not task.get("url") or not task.get("prompt"):
            raise ValueError(f"Each task needs id, url, and prompt: {task!r}")
        result.append(task)
    return result


def select_tasks(tasks: list[dict[str, Any]], ids: list[str] | None = None) -> list[dict[str, Any]]:
    if not ids:
        return tasks
    wanted = set(ids)
    selected = [task for task in tasks if task["id"] in wanted]
    missing = wanted - {task["id"] for task in selected}
    if missing:
        raise ValueError("Unknown task id(s): " + ", ".join(sorted(missing)))
    return selected


def _easter_sunday(year: int) -> date:
    """Gregorian Easter calculation, sufficient for UK bank-holiday dates."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _uk_bank_holidays(year: int) -> list[tuple[str, date]]:
    easter = _easter_sunday(year)
    candidates = [
        ("New Year's Day", date(year, 1, 1)),
        ("Good Friday", easter - timedelta(days=2)),
        ("Easter Monday", easter + timedelta(days=1)),
        ("Early May bank holiday", date(year, 5, 1)),
        ("Spring bank holiday", date(year, 5, 31)),
        ("Summer bank holiday", date(year, 8, 31)),
        ("Christmas Day", date(year, 12, 25)),
        ("Boxing Day", date(year, 12, 26)),
    ]
    # First Monday / last Monday rules.
    early = candidates[3][1]
    candidates[3] = (candidates[3][0], early + timedelta(days=(7 - early.weekday()) % 7))
    spring = candidates[4][1]
    candidates[4] = (candidates[4][0], spring - timedelta(days=spring.weekday()))
    summer = candidates[5][1]
    candidates[5] = (candidates[5][0], summer - timedelta(days=summer.weekday()))

    observed: list[tuple[str, date]] = []
    used: set[date] = set()
    for name, holiday in sorted(candidates, key=lambda item: item[1]):
        day = holiday
        suffix = ""
        if day.weekday() >= 5 or day in used:
            day += timedelta(days=(7 - day.weekday()) % 7 or 7)
            while day in used or day.weekday() >= 5:
                day += timedelta(days=1)
            suffix = " (substitute day)"
        used.add(day)
        observed.append((name + suffix, day))
    return observed


def _next_uk_bank_holiday(today: date | None = None) -> tuple[str, date]:
    current = today or date.today()
    for year in (current.year, current.year + 1):
        for name, holiday in _uk_bank_holidays(year):
            if holiday >= current:
                return name, holiday
    raise RuntimeError("could not calculate next UK bank holiday")


def _dynamic_checks(rubric: dict[str, Any], normalized: str) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    holiday_spec = rubric.get("uk_next_bank_holiday")
    if holiday_spec:
        name, holiday = _next_uk_bank_holiday()
        date_values = [
            holiday.strftime("%d %B %Y"),
            holiday.strftime("%-d %B %Y"),
            holiday.strftime("%d/%m/%Y"),
            holiday.strftime("%-d/%-m/%Y"),
        ]
        checks.extend([
            {"id": "region", "any": [holiday_spec.get("region", "England and Wales")], "weight": 0.2},
            {"id": "holiday", "any": [name], "weight": 0.4},
            {"id": "date", "any": date_values, "weight": 0.4},
        ])
    return checks


def evaluate_answer(task: dict[str, Any], answer: str) -> dict[str, Any]:
    """Score an answer using only the task's declarative rubric."""
    rubric = task.get("rubric") or {}
    if rubric.get("mode") == "manual":
        return {"mode": "manual", "passed": None, "score": None, "reason": rubric.get("notes", "Manual review")}
    normalized = normalize_text(answer)
    checks: list[dict[str, Any]] = []
    total_weight = 0.0
    earned = 0.0
    fact_values = list(rubric.get("facts") or []) + _dynamic_checks(rubric, normalized)

    for index, fact in enumerate(fact_values, start=1):
        if isinstance(fact, str):
            fact = {"id": f"fact_{index}", "any": [fact]}
        aliases = fact.get("any") or fact.get("contains") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        weight = float(fact.get("weight", 1.0))
        matched_alias = next((alias for alias in aliases if _matches(normalized, alias)), None)
        matched = matched_alias is not None
        checks.append({
            "id": fact.get("id", f"fact_{index}"),
            "matched": matched,
            "matched_alias": matched_alias,
            "aliases": list(aliases),
            "weight": weight,
        })
        total_weight += weight
        if matched:
            earned += weight

    forbidden = rubric.get("forbidden") or []
    if isinstance(forbidden, str):
        forbidden = [forbidden]
    forbidden_hits = [value for value in forbidden if _matches(normalized, value)]
    penalty = float(rubric.get("forbidden_penalty", 1.0)) if forbidden_hits else 0.0

    min_lines = rubric.get("min_answer_lines")
    lines = [line.strip() for line in str(answer or "").splitlines() if line.strip()]
    line_check = None
    if min_lines is not None:
        minimum = int(min_lines)
        line_check = {"minimum": minimum, "actual": len(lines), "passed": len(lines) >= minimum}

    score = max(0.0, min(1.0, (earned / total_weight if total_weight else 0.0) - penalty))
    threshold = float(rubric.get("threshold", 1.0 if checks else 0.0))
    passed = score >= threshold and not forbidden_hits and (line_check is None or line_check["passed"])
    return {
        "mode": "deterministic",
        "passed": passed,
        "score": round(score, 4),
        "threshold": threshold,
        "facts": checks,
        "missing": [check["id"] for check in checks if not check["matched"]],
        "forbidden_hits": forbidden_hits,
        "line_check": line_check,
        "answer_characters": len(str(answer or "")),
    }


def judge_with_llm(
    task: dict[str, Any],
    answer: str,
    *,
    api_key: str,
    model: str,
    timeout: int = 300,
) -> dict[str, Any]:
    """Optional judge; never used by the deterministic default."""
    from benchmark.compare_web_search import OpenRouterClient

    rubric = task.get("rubric") or {}
    client = OpenRouterClient(api_key=api_key, model=model, timeout=timeout)
    response = client.complete(
        [
            {
                "role": "system",
                "content": (
                    "Evaluate the answer against the supplied rubric. Do not infer facts "
                    "that are absent. Return only JSON with keys score (0 to 1), passed, "
                    "missing, and reason."
                ),
            },
            {
                "role": "user",
                "content": json.dumps({
                    "task": task.get("prompt", ""),
                    "rubric": rubric,
                    "answer": answer,
                }, ensure_ascii=False),
            },
        ],
        [],
        tool_choice="none",
    )
    raw = str(response["choices"][0]["message"].get("content") or "").strip()
    candidate = raw
    if "```" in candidate:
        candidate = candidate.replace("```json", "").replace("```", "").strip()
    match = re.search(r"\{.*\}", candidate, flags=re.DOTALL)
    if match:
        candidate = match.group(0)
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        parsed = {"score": None, "passed": None, "missing": [], "reason": raw[:1000], "parse_error": True}
    parsed["mode"] = "llm"
    parsed["model"] = response.get("model") or model
    parsed["usage"] = response.get("usage") or {}
    return parsed
