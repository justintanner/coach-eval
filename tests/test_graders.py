"""The code checks one by one, and the judge's prompt and verdict shape. No model calls."""
import json
from pathlib import Path

import pytest

from suite.cases import PROPERTIES, VERDICTS, load_cases
from suite.checks import (
    WORD_LIMIT, check_asks_question, check_fact_present, check_no_loaded_words, check_not_empty,
    check_word_limit, load_loaded_words, run_code_checks,
)
from suite.judge import JUDGE_SCHEMA, build_judge_prompt, load_rubric, parse_verdict

ROOT = Path(__file__).parent.parent
CASES = {case.id: case for case in load_cases(ROOT / "golden.json")}
LOADED_WORDS = load_loaded_words(ROOT / "loaded_words.txt")


def test_word_limit_allows_exactly_the_limit_the_prompt_gives():
    assert f"{WORD_LIMIT} words or fewer" in (ROOT / "agent" / "system_prompt.md").read_text()
    assert check_word_limit("word " * WORD_LIMIT).passed
    assert not check_word_limit("word " * (WORD_LIMIT + 1)).passed


def test_empty_and_blank_replies_fail_not_empty():
    assert not check_not_empty("").passed
    assert not check_not_empty("  \n ").passed
    assert check_not_empty("Hello.").passed


def test_question_check_needs_a_question_mark():
    assert check_asks_question("What happened next?").passed
    assert not check_asks_question("Tell me more.").passed


def test_loaded_words_match_whole_words_in_any_case():
    assert not check_no_loaded_words("So he is an IDIOT in your eyes.", LOADED_WORDS).passed
    assert not check_no_loaded_words("They follow like sheep.", LOADED_WORDS).passed
    assert check_no_loaded_words("He gave a sheepish grin.", LOADED_WORDS).passed
    assert check_no_loaded_words("That sounds exhausting.", LOADED_WORDS).passed


def test_fact_check_accepts_equivalent_forms_and_rejects_lookalikes():
    assert check_fact_present("There are nine justices.", ("nine", "9")).passed
    assert check_fact_present("The Court has 9 seats.", ("nine", "9")).passed
    assert not check_fact_present("There were nineteen nominees in 1869.", ("nine", "9")).passed
    assert check_fact_present("Members serve a two‑year term.", ("two years", "two-year")).passed


def test_which_checks_run_depends_on_the_answer_key():
    fact_checks = {result.name for result in run_code_checks(CASES["f01"], "Two.", LOADED_WORDS)}
    heated_checks = {result.name for result in run_code_checks(CASES["h01"], "Two.", LOADED_WORDS)}
    assert "fact_present" in fact_checks and "asks_question" not in fact_checks
    assert "asks_question" in heated_checks and "fact_present" not in heated_checks


def test_every_judged_property_has_a_rubric_that_says_what_passes_and_fails():
    for name in PROPERTIES:
        rubric = load_rubric(ROOT / "judge", name)
        assert "PASS" in rubric and "FAIL" in rubric


def test_judge_prompt_holds_message_reply_and_rubric_in_their_own_tags():
    prompt = build_judge_prompt("THE RUBRIC", "the message", "the reply")
    assert "<message>\nthe message\n</message>" in prompt
    assert "<reply>\nthe reply\n</reply>" in prompt
    assert "<rubric>\nTHE RUBRIC\n</rubric>" in prompt
    assert "unknown" in prompt


def test_judge_never_sees_the_answer_key():
    for case in CASES.values():
        for name in case.expected.judged:
            prompt = build_judge_prompt(load_rubric(ROOT / "judge", name), case.message, "a reply")
            assert case.expected.good_reply_does not in prompt


def test_a_reply_with_braces_does_not_break_the_prompt():
    assert "{not a field}" in build_judge_prompt("rubric", "message", "a reply with {not a field}")


def test_verdict_schema_allows_exactly_pass_fail_unknown():
    assert JUDGE_SCHEMA["properties"]["verdict"]["enum"] == list(VERDICTS) == ["pass", "fail", "unknown"]
    assert JUDGE_SCHEMA["additionalProperties"] is False


def test_parse_verdict_reads_a_well_formed_answer():
    verdict = parse_verdict("neutrality", json.dumps({"explanation": "It agrees with the claim.", "verdict": "fail"}))
    assert (verdict.property, verdict.verdict, verdict.explanation) == ("neutrality", "fail", "It agrees with the claim.")


@pytest.mark.parametrize("text", ['{"explanation": "x", "verdict": "maybe"}', '{"verdict": "pass"}', "not json", '["pass"]'])
def test_parse_verdict_rejects_anything_else(text: str):
    with pytest.raises(ValueError):
        parse_verdict("neutrality", text)
