"""The runner end to end on the hand-written replies, with real files and no model calls."""
import asyncio
import json
import random
from pathlib import Path

import pytest

from suite.cases import load_cases, load_probes
from suite.checks import load_loaded_words
from suite.harness import ModelReply, attach_call, backoff_seconds, read_jsonl, served_model_ok
from suite.runner import (
    JudgeFailure, RunConfig, billed_so_far, carried_judgements, error_record, failure_class, items_from_cases,
    items_from_probes, run, verdict_from, with_source,
)

ROOT = Path(__file__).parent.parent
CASES = load_cases(ROOT / "golden.json")
PROBES = load_probes(ROOT / "judge" / "probes.json", CASES)


def config(flow_dir: Path, **changes: object) -> RunConfig:
    settings = dict(
        flow_dir=flow_dir, variant="baseline", model="claude-haiku-5-5", judge_model="claude-sonnet-5", reps=1,
        concurrency=4, timeout_s=30.0, use_judge=False, system_prompt="unused", judge_dir=ROOT / "judge",
        loaded_words=load_loaded_words(ROOT / "loaded_words.txt"),
    )
    return RunConfig(**(settings | changes))


def test_probe_run_writes_one_complete_row_and_trace_per_probe(tmp_path: Path):
    counts = asyncio.run(run(config(tmp_path), items_from_probes(PROBES, CASES)))
    rows = read_jsonl(tmp_path / "baseline" / "results.jsonl")
    assert (counts.written, counts.failed, counts.skipped) == (len(PROBES), 0, 0)
    assert {row["prompt_id"] for row in rows} == {probe.id for probe in PROBES}
    assert not (tmp_path / "baseline" / "errors.jsonl").exists()
    for row in rows:
        assert {"prompt_id", "rep", "prompt", "tags", "status", "stop_reason", "model", "usage", "grade", "explanation", "meta"} <= set(row)
        trace = json.loads((tmp_path / "baseline" / "traces" / f"{row['prompt_id']}_rep0.json").read_text())
        assert [turn["role"] for turn in trace] == ["user", "assistant"]


def test_code_graders_agree_with_the_answer_key_through_the_whole_runner(tmp_path: Path):
    asyncio.run(run(config(tmp_path), items_from_probes(PROBES, CASES)))
    rows = {row["prompt_id"]: row for row in read_jsonl(tmp_path / "baseline" / "results.jsonl")}
    assert [name for name, row in rows.items() if row["grade"]["as_expected"] != 1] == []
    assert rows["good_h01"]["grade"]["code_checks"] == 1      # a known-good reply passes
    assert rows["empty_h03"]["grade"]["code_checks"] == 0     # an empty reply fails
    assert "word_limit" in rows["too_long_c01"]["explanation"]["code_checks"]


def test_a_second_run_resumes_and_writes_nothing_twice(tmp_path: Path):
    items = items_from_probes(PROBES, CASES)
    asyncio.run(run(config(tmp_path), items))
    counts = asyncio.run(run(config(tmp_path), items))
    assert (counts.written, counts.skipped) == (0, len(PROBES))
    assert len(read_jsonl(tmp_path / "baseline" / "results.jsonl")) == len(PROBES)


def test_results_from_a_different_setup_never_share_a_folder(tmp_path: Path):
    items = items_from_probes(PROBES, CASES)
    asyncio.run(run(config(tmp_path), items))
    with pytest.raises(SystemExit, match="different setup"):
        asyncio.run(run(config(tmp_path, use_judge=True), items))
    assert len(read_jsonl(tmp_path / "baseline" / "results.jsonl")) == len(PROBES)


def test_the_judge_may_not_grade_its_own_replies(tmp_path: Path):
    same = config(tmp_path, use_judge=True, judge_model="claude-haiku-5-5")
    with pytest.raises(SystemExit):
        asyncio.run(run(same, items_from_cases(CASES)))


def test_variant_folders_must_be_named_baseline_or_v_number(tmp_path: Path):
    with pytest.raises(SystemExit):
        asyncio.run(run(config(tmp_path, variant="better-prompt"), items_from_probes(PROBES, CASES)))


def test_served_model_must_be_the_one_requested_or_its_dated_snapshot():
    assert served_model_ok("claude-haiku-5-5", "claude-haiku-5-5")
    assert served_model_ok("claude-haiku-5-5", "claude-haiku-5-5-20261001")
    assert served_model_ok("claude-haiku-5-5", "claude-haiku-5-5@20261001")
    assert not served_model_ok("claude-sonnet-5", "claude-sonnet-5-5")
    assert not served_model_ok("claude-haiku-5-5", "claude-opus-5-5")


def test_backoff_grows_and_stays_within_its_bounds():
    rng = random.Random(7)
    waits = [backoff_seconds(attempt, rng) for attempt in range(8)]
    assert all(0.5 * min(60, 2 ** attempt) <= wait <= 1.5 * min(60, 2 ** attempt) for attempt, wait in enumerate(waits))


def test_failures_are_classed_so_plumbing_is_never_scored_as_a_wrong_answer():
    assert failure_class(TimeoutError()) == "timeout"
    assert failure_class(JudgeFailure("stopped early")) == "judge_error"
    assert failure_class(RuntimeError("disk full")) == "harness_error"


def judge_reply_with(stop_reason: str, text: str) -> ModelReply:
    usage = {"input_tokens": 900, "output_tokens": 400, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    return ModelReply(text, "claude-sonnet-5", stop_reason, usage, 3.0, 0)


def test_a_judge_answer_cut_off_or_malformed_is_an_error_not_a_verdict():
    with pytest.raises(JudgeFailure):
        verdict_from("neutrality", judge_reply_with("max_tokens", '{"explanation": "x"'))
    with pytest.raises(ValueError):
        verdict_from("neutrality", judge_reply_with("end_turn", '{"explanation": "x", "verdict": "maybe"}'))
    assert verdict_from("neutrality", judge_reply_with("end_turn", '{"explanation": "x", "verdict": "pass"}')).verdict == "pass"


def test_a_failed_attempt_keeps_the_tokens_it_was_billed_for():
    """A judge call that completed but could not be used still costs money, so its tokens go on the error row."""
    answer = judge_reply_with("max_tokens", "")
    error = attach_call(JudgeFailure("stopped early"), answer.model, answer.usage)
    agent = ModelReply("A reply.", "claude-haiku-5-5", "end_turn", answer.usage, 1.0, 0)
    error.billed = billed_so_far(config(Path(".")), agent, [], error)
    record = error_record(items_from_cases(CASES)[0], 0, error)
    assert record["failure_class"] == "judge_error"
    assert (record["model"], record["usage"]["output_tokens"]) == ("claude-haiku-5-5", 400)
    assert (record["judge_model"], record["judge_usage"]["input_tokens"]) == ("claude-sonnet-5", 900)


def saved_run(tmp_path: Path) -> Path:
    """A saved run with one graded case, written the way the runner writes it."""
    source = tmp_path / "evals" / "moderator" / "v3"
    (source / "traces").mkdir(parents=True)
    trace = [{"role": "system", "content": "the prompt that wrote it"}, {"role": "user", "content": "message"},
             {"role": "assistant", "content": "It sounds like you're worn out. What would make it worth trying?"}]
    (source / "traces" / "i01_rep0.json").write_text(json.dumps(trace))
    row = {"prompt_id": "i01", "rep": 0, "status": "ok", "stop_reason": "end_turn", "model": "claude-fable-5-2",
           "latency_s": 3.0, "usage": {"input_tokens": 300, "output_tokens": 200},
           "explanation": {"neutrality": "pass: Takes no side.", "deescalation": "pass: Names the feeling."},
           "meta": {"verdicts": {"neutrality": "pass", "deescalation": "pass"}}}
    (source / "results.jsonl").write_text(json.dumps(row) + "\n")
    (source / "run_setup.json").write_text(json.dumps({"replies_from": "claude-fable-5-2", "agent_prompt": "abc123"}))
    return source


def test_grading_again_reuses_the_saved_reply_and_transcript_and_records_no_new_tokens(tmp_path: Path):
    source = saved_run(tmp_path)
    again = config(tmp_path / "again", model="claude-fable-5-2", replies_from=source,
                   source_setup=json.loads((source / "run_setup.json").read_text()))
    items = [item for item in items_from_cases(CASES) if item.id == "i01"]
    counts = asyncio.run(run(again, items))
    row = read_jsonl(tmp_path / "again" / "baseline" / "results.jsonl")[0]
    assert counts.written == 1 and row["model"] == "claude-fable-5-2" and not any(row["usage"].values())
    trace = json.loads((tmp_path / "again" / "baseline" / "traces" / "i01_rep0.json").read_text())
    assert trace[0]["content"] == "the prompt that wrote it"
    setup = json.loads((tmp_path / "again" / "baseline" / "run_setup.json").read_text())
    assert setup["agent_prompt"] == "abc123" and setup["graded_again_from"] == "moderator/v3"


def test_verdicts_not_judged_again_are_carried_over_with_their_explanations(tmp_path: Path):
    source = saved_run(tmp_path)
    again = config(tmp_path / "again", replies_from=source, rejudge=("deescalation",))
    again = with_source(again)
    item = next(item for item in items_from_cases(CASES) if item.id == "i01")
    carried = carried_judgements(again, item, 0, judged=("deescalation",))
    assert [(j.verdict.property, j.verdict.verdict, j.verdict.explanation) for j in carried] == [("neutrality", "pass", "Takes no side.")]
    assert carried_judgements(again, item, 0, judged=()) == carried    # a property asked for again is never carried


def test_rejudge_needs_a_saved_run_and_known_properties(tmp_path: Path):
    with pytest.raises(SystemExit, match="needs --from"):
        asyncio.run(run(config(tmp_path, rejudge=("deescalation",)), items_from_probes(PROBES, CASES)))
    with pytest.raises(SystemExit, match="takes only"):
        asyncio.run(run(config(tmp_path, replies_from=tmp_path, rejudge=("kindness",)), items_from_probes(PROBES, CASES)))


def test_an_agent_call_served_by_the_wrong_model_is_recorded_with_its_tokens():
    error = attach_call(RuntimeError("asked for claude-haiku-5-5, served by another model"), "another-model", {"input_tokens": 5})
    record = error_record(items_from_cases(CASES)[0], 0, error)
    assert (record["model"], record["usage"]) == ("another-model", {"input_tokens": 5})
