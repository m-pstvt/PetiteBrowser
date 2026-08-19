import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from benchmark.task_eval import evaluate_answer, load_tasks, normalize_text, select_tasks, _next_uk_bank_holiday


def test_normalize_text_handles_case_punctuation_and_underscores():
    assert normalize_text("Input_file_options: FFMPEG!") == "input file options ffmpeg"


def test_deterministic_rubric_accepts_paraphrased_fact_answer():
    task = {
        "id": "facts",
        "url": "https://example.com",
        "prompt": "facts",
        "rubric": {
            "facts": [
                {"id": "name", "any": ["Example Product"], "weight": 0.5},
                {"id": "price", "any": ["£12.50", "12.50"], "weight": 0.5},
            ]
        },
    }
    result = evaluate_answer(task, "The example product costs £12.50.")
    assert result["passed"] is True
    assert result["score"] == 1.0


def test_deterministic_rubric_reports_missing_facts_and_forbidden_hits():
    task = {
        "id": "facts", "url": "https://example.com", "prompt": "facts",
        "rubric": {"facts": ["Wiltshire"], "forbidden": ["captcha"]},
    }
    result = evaluate_answer(task, "Access denied: captcha")
    assert result["passed"] is False
    assert result["missing"] == ["fact_1"]
    assert result["forbidden_hits"] == ["captcha"]


def test_demo_manifest_loads_and_task_selection_is_strict():
    tasks = load_tasks("benchmark/tasks/demo.json")
    assert len(tasks) >= 5
    assert select_tasks(tasks, ["stonehenge-facts"])[0]["id"] == "stonehenge-facts"


def test_dynamic_uk_bank_holiday_rubric_uses_current_schedule():
    name, holiday = _next_uk_bank_holiday()
    task = {
        "id": "holiday", "url": "https://www.gov.uk/bank-holidays", "prompt": "next",
        "rubric": {"uk_next_bank_holiday": {"region": "England and Wales"}},
    }
    answer = f"England and Wales: {name}, {holiday.strftime('%-d %B %Y')}"
    result = evaluate_answer(task, answer)
    assert result["passed"] is True


def test_manual_rubric_is_not_scored_as_failure():
    task = {"id": "live", "url": "https://example.com", "prompt": "live", "rubric": {"mode": "manual"}}
    result = evaluate_answer(task, "some answer")
    assert result["mode"] == "manual"
    assert result["passed"] is None
