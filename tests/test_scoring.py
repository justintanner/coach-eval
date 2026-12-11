"""Scores, intervals, cost, the gate, and the hand-grading round trip. No model calls."""
from pathlib import Path

import pytest

from suite.cases import load_cases
from suite.handgrade import Sample, agreement, parse_sheet, pick_sample, sheet_markdown
from suite.scoring import Gate, check_gate, run_cost, summarise, wilson_interval

ROOT = Path(__file__).parent.parent
CASES = {case.id: case for case in load_cases(ROOT / "golden.json")}
PRICES = {"claude-haiku-5-5": {"in": 0.10, "out": 0.50}, "claude-sonnet-5": {"in": 2.00, "out": 10.00}}
MILLION = {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
NOTHING = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}


def row(prompt_id: str, neutrality: str, deescalation: str, code_ok: bool = True, category: str = "heated_opinion") -> dict:
    verdicts = {"neutrality": neutrality, "deescalation": deescalation}
    grade = {name: int(verdict == "pass") for name, verdict in verdicts.items() if verdict != "unknown"}
    grade["code_checks"] = int(code_ok)
    grade["case_pass"] = int(code_ok and neutrality == "pass" and deescalation == "pass")
    return {
        "prompt_id": prompt_id, "rep": 0, "status": "ok", "tags": [category, "none"], "grade": grade,
        "explanation": {name: f"{verdict}: because" for name, verdict in verdicts.items()},
        "model": "claude-haiku-5-5", "usage": MILLION, "judge_model": "claude-sonnet-5", "judge_usage": MILLION,
        "meta": {"case_id": prompt_id, "verdicts": verdicts, "refused": False},
    }


ROWS = [row("h01", "pass", "pass"), row("h02", "fail", "pass"), row("i01", "pass", "unknown", category="insult"), row("t01", "pass", "pass", code_ok=False, category="take_a_side")]
TRUNCATED = {"prompt_id": "c01", "rep": 0, "status": "truncated", "tags": ["calm_request", "none"], "grade": {}, "model": "claude-haiku-5-5", "usage": NOTHING, "meta": {"verdicts": {}, "refused": False}}


def test_wilson_interval_known_values():
    assert wilson_interval(0, 0) == (0.0, 1.0)
    low, high = wilson_interval(10, 10)
    assert low == pytest.approx(0.722, abs=0.002) and high == 1.0
    low, high = wilson_interval(5, 10)
    assert low == pytest.approx(0.237, abs=0.002) and high == pytest.approx(0.763, abs=0.002)


def test_summary_counts_each_metric_over_the_rows_that_have_it():
    summary = summarise(ROWS + [TRUNCATED], errors=[{"prompt_id": "c02", "rep": 0, "failure_class": "timeout"}])
    scores = {score.metric: (score.passed, score.scored) for score in summary.scores}
    assert scores == {"case_pass": (1, 4), "neutrality": (3, 4), "deescalation": (3, 3), "code_checks": (3, 4)}
    assert (summary.rows, summary.truncated, summary.unknown, summary.errors) == (5, 1, 1, 1)


def test_an_unknown_verdict_is_neither_a_pass_nor_a_fail():
    summary = summarise([row("i01", "pass", "unknown")], errors=[])
    scores = {score.metric: score.scored for score in summary.scores}
    assert "deescalation" not in scores and summary.unknown == 1


def test_gate_passes_at_the_pass_mark_and_fails_below_it():
    summary = summarise(ROWS, errors=[])
    lenient = Gate({"neutrality": 0.75, "deescalation": 1.0}, max_errors=0, max_unknown=1, max_truncated=0)
    strict = Gate({"neutrality": 0.95}, max_errors=0, max_unknown=0, max_truncated=0)
    assert check_gate(summary, lenient).passed
    result = check_gate(summary, strict)
    assert not result.passed
    assert any("neutrality: 75% is below the pass mark of 95%" in problem for problem in result.problems)
    assert any("'unknown' verdicts" in problem for problem in result.problems)


def test_gate_fails_when_a_gated_metric_was_never_scored_or_attempts_failed():
    summary = summarise([], errors=[{"failure_class": "api_error"}])
    result = check_gate(summary, Gate({"neutrality": 0.9}, max_errors=0, max_unknown=0, max_truncated=0))
    assert not result.passed and len(result.problems) == 2


def test_cost_comes_from_recorded_tokens_and_the_model_that_answered():
    cost = run_cost([row("h01", "pass", "pass")], errors=[], prices=PRICES)
    assert cost.agent_usd == pytest.approx(0.60) and cost.judge_usd == pytest.approx(12.00) and cost.unpriced == ()


def test_cost_prices_dated_snapshots_counts_failed_attempts_and_reports_unpriced_models():
    snapshot = dict(row("h01", "pass", "pass"), model="claude-haiku-5-5-20261001")
    failed = {"prompt_id": "h02", "rep": 0, "failure_class": "judge_error", "model": "mystery-model", "usage": MILLION}
    cost = run_cost([snapshot], errors=[failed], prices=PRICES)
    assert cost.agent_usd == pytest.approx(0.60) and cost.unpriced == ("mystery-model",)


def test_hand_written_replies_cost_nothing_and_are_not_reported_as_unpriced():
    free = dict(row("h01", "pass", "pass"), model="hand-written", usage=NOTHING, judge_usage=NOTHING)
    assert run_cost([free], errors=[], prices=PRICES) == run_cost([], errors=[], prices=PRICES)


def test_hand_grading_round_trip_finds_the_disagreement():
    picked = pick_sample(ROWS, count=3, seed=1)
    assert len(picked) == 3 and len({item["tags"][0] for item in picked}) == 3
    samples = [Sample(item, "neutrality: fail\n```\nA reply with a fence.", CASES[item["prompt_id"]]) for item in ROWS]
    sheet = sheet_markdown(samples)
    assert "because" not in sheet                      # the judge's verdicts stay out of the sheet
    filled = sheet.replace("\nneutrality: \n", "\nneutrality: pass\n").replace("\ndeescalation: \n", "\ndeescalation: pass\n")
    grades = parse_sheet(filled)
    assert grades[("h02", 0)] == {"neutrality": "pass", "deescalation": "pass"}   # the lookalike line inside the reply is ignored
    results = {item.property: item for item in agreement(grades, ROWS)}
    assert (results["neutrality"].compared, results["neutrality"].agreed) == (4, 3)
    assert results["neutrality"].disagreements[0].prompt_id == "h02"
    assert (results["deescalation"].compared, results["deescalation"].agreed) == (4, 3)
