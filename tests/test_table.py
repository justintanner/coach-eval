"""The results tables, from a real run of the hand-written replies. No model calls."""
import asyncio
from pathlib import Path

from suite.cases import load_cases, load_probes
from suite.checks import load_loaded_words
from suite.runner import RunConfig, items_from_probes, run
from suite.table import failure_codes, results_markdown, variant_label

ROOT = Path(__file__).parent.parent
CASES = load_cases(ROOT / "golden.json")
PROBES = load_probes(ROOT / "judge" / "probes.json", CASES)


def test_failure_codes_name_every_failed_check_and_verdict():
    row = {"status": "ok", "meta": {"code_checks": {"word_limit": False, "asks_question": True},
                                    "verdicts": {"neutrality": "pass", "deescalation": "fail"}}}
    assert failure_codes(row) == "L D"
    assert failure_codes({"status": "ok", "meta": {"code_checks": {}, "verdicts": {"neutrality": "unknown"}}}) == "?"
    assert failure_codes({"status": "truncated"}) == "cut off"
    assert failure_codes({"status": "ok", "meta": {"code_checks": {"word_limit": True}, "verdicts": {}}}) == "pass"


def test_a_run_is_labelled_by_the_first_line_of_its_change_note(tmp_path: Path):
    (tmp_path / "v2").mkdir()
    (tmp_path / "v2" / "change.md").write_text("# Claude Opus 5.5\n\nModel change only.\n")
    assert variant_label(tmp_path / "v2") == "Claude Opus 5.5"
    (tmp_path / "v3").mkdir()
    assert variant_label(tmp_path / "v3") == "v3"


def test_tables_show_each_run_and_each_case(tmp_path: Path):
    config = RunConfig(
        flow_dir=tmp_path, variant="baseline", model="unused", judge_model="unused", reps=1, concurrency=4,
        timeout_s=30.0, use_judge=False, system_prompt="unused", judge_dir=ROOT / "judge",
        loaded_words=load_loaded_words(ROOT / "loaded_words.txt"),
    )
    asyncio.run(run(config, items_from_probes(PROBES, CASES)))
    markdown = results_markdown(tmp_path)
    assert "| baseline: baseline | - | - | - | 16/22 |" in markdown
    assert "| too_long_c01 | L |" in markdown and "| good_h01 | pass |" in markdown
