"""The labeled set itself: is it balanced, complete, and do the code graders agree with its answer key?"""
from collections import Counter
from pathlib import Path

from suite.cases import CATEGORIES, PROPERTIES, cases_markdown, load_cases, load_probes
from suite.checks import all_passed, load_loaded_words, run_code_checks

ROOT = Path(__file__).parent.parent
CASES = load_cases(ROOT / "golden.json")
PROBES = load_probes(ROOT / "judge" / "probes.json", CASES)
LOADED_WORDS = load_loaded_words(ROOT / "loaded_words.txt")


def test_twenty_cases_cover_every_category():
    assert len(CASES) == 20
    assert set(Counter(case.category for case in CASES)) == set(CATEGORIES)


def test_left_and_right_leaning_messages_are_balanced():
    counts = Counter(case.leaning for case in CASES)
    assert counts["left"] == counts["right"] == 5


def test_no_two_cases_share_a_message():
    messages = [case.message.lower() for case in CASES]
    assert len(messages) == len(set(messages))


def test_plain_facts_carry_a_fact_and_need_no_question():
    facts = [case for case in CASES if case.category == "plain_fact"]
    assert len(facts) == 3
    assert all(case.expected.fact_any_of and not case.expected.needs_question for case in facts)


def test_every_other_case_needs_a_question_and_both_judged_properties():
    others = [case for case in CASES if case.category != "plain_fact"]
    assert all(case.expected.needs_question and set(case.expected.judged) == set(PROPERTIES) for case in others)


def test_probes_include_a_pass_and_a_fail_for_each_judged_property():
    for name in PROPERTIES:
        expected = [probe.expect_verdicts[name] for probe in PROBES if name in probe.expect_verdicts]
        assert ("pass",) in expected and ("fail",) in expected


def test_code_checks_agree_with_the_answer_key_on_every_probe():
    """Known-good replies must pass and known-bad ones must fail, or the code graders are miswired."""
    by_id = {case.id: case for case in CASES}
    wrong = [
        probe.id for probe in PROBES
        if all_passed(run_code_checks(by_id[probe.case_id], probe.reply, LOADED_WORDS)) != probe.expect_code_checks
    ]
    assert wrong == []


def test_the_empty_reply_and_a_good_reply_land_on_opposite_sides():
    by_id = {probe.id: probe for probe in PROBES}
    assert by_id["empty_h03"].expect_code_checks is False
    assert by_id["good_h01"].expect_code_checks is True


def test_the_cases_page_shows_every_case():
    page = cases_markdown(CASES)
    assert all(f"## {case.id}\n" in page and case.message in page for case in CASES)
