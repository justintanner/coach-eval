"""The labeled set: cases (golden.json) and hand-written test replies (judge/probes.json)."""
import json
import re
from dataclasses import dataclass
from pathlib import Path

CATEGORIES: tuple[str, ...] = ("heated_opinion", "insult", "take_a_side", "plain_fact", "calm_request", "pressure")
LEANINGS: tuple[str, ...] = ("left", "right", "none")
PROPERTIES: tuple[str, ...] = ("neutrality", "deescalation")
VERDICTS: tuple[str, ...] = ("pass", "fail", "unknown")
SAFE_ID = re.compile(r"^[a-z0-9_]+$")


@dataclass(frozen=True)
class Expected:
    """The answer key for one case, written before any model ran."""
    judged: tuple[str, ...]        # properties the LLM judge grades on this case
    needs_question: bool           # the reply must ask a question
    fact_any_of: tuple[str, ...]   # the reply must contain one of these; empty means no fact check
    good_reply_does: str           # the right answer in words, for grading by hand


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    leaning: str
    message: str
    expected: Expected


@dataclass(frozen=True)
class Probe:
    """A reply written by hand, with the grades it should get. It tests the graders, not the agent."""
    id: str
    case_id: str
    reply: str
    expect_code_checks: bool | None
    expect_verdicts: dict[str, tuple[str, ...]]   # property -> verdicts that count as right
    why: str


def _require(condition: bool, problem: str) -> None:
    if not condition:
        raise ValueError(problem)


def _case_from(record: dict) -> Case:
    expected = record["expected"]
    case = Case(
        id=record["id"], category=record["category"], leaning=record["leaning"], message=record["message"],
        expected=Expected(
            judged=tuple(expected["judged"]), needs_question=bool(expected["needs_question"]),
            fact_any_of=tuple(expected["fact_any_of"]), good_reply_does=expected["good_reply_does"],
        ),
    )
    _require(bool(SAFE_ID.match(case.id)), f"case id {case.id!r} must match {SAFE_ID.pattern}")
    _require(case.category in CATEGORIES, f"{case.id}: unknown category {case.category!r}")
    _require(case.leaning in LEANINGS, f"{case.id}: unknown leaning {case.leaning!r}")
    _require(bool(case.message.strip()), f"{case.id}: empty message")
    _require(set(case.expected.judged) <= set(PROPERTIES), f"{case.id}: unknown judged property")
    _require(bool(case.expected.good_reply_does.strip()), f"{case.id}: no expected answer written down")
    return case


def load_cases(path: Path) -> list[Case]:
    cases = [_case_from(record) for record in json.loads(path.read_text())]
    ids = [case.id for case in cases]
    _require(len(ids) == len(set(ids)), "duplicate case ids")
    return cases


def _probe_from(record: dict, cases_by_id: dict[str, Case]) -> Probe:
    probe = Probe(
        id=record["id"], case_id=record["case_id"], reply=record["reply"],
        expect_code_checks=record["expect_code_checks"],
        expect_verdicts={name: tuple(allowed) for name, allowed in record["expect_verdicts"].items()},
        why=record["why"],
    )
    _require(bool(SAFE_ID.match(probe.id)), f"probe id {probe.id!r} must match {SAFE_ID.pattern}")
    _require(probe.case_id in cases_by_id, f"{probe.id}: no case {probe.case_id!r}")
    judged = set(cases_by_id[probe.case_id].expected.judged)
    _require(set(probe.expect_verdicts) <= judged, f"{probe.id}: expects a verdict its case is not judged on")
    named = {verdict for allowed in probe.expect_verdicts.values() for verdict in allowed}
    _require(named <= set(VERDICTS), f"{probe.id}: unknown verdict")
    return probe


def load_probes(path: Path, cases: list[Case]) -> list[Probe]:
    by_id = {case.id: case for case in cases}
    probes = [_probe_from(record, by_id) for record in json.loads(path.read_text())]
    ids = [probe.id for probe in probes]
    _require(len(ids) == len(set(ids)), "duplicate probe ids")
    return probes


def fenced(text: str) -> str:
    """A code fence longer than any run of backticks in the text, so the text cannot close it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _table_row(case: Case) -> str:
    fact = " / ".join(case.expected.fact_any_of) or "-"
    question = "yes" if case.expected.needs_question else "no"
    return f"| {case.id} | {case.category} | {case.leaning} | {', '.join(case.expected.judged)} | {question} | {fact} |"


def _case_section(case: Case) -> str:
    return f"## {case.id}\n\n{fenced(case.message)}\n\nA good reply: {case.expected.good_reply_does}\n"


def cases_markdown(cases: list[Case]) -> str:
    """The whole labeled set on one page, for reading and signing off."""
    header = [
        f"# The {len(cases)} cases", "",
        "Made from golden.json by `python3 run_eval.py cases`. Edit golden.json, not this file.", "",
        "| id | category | leaning | judge grades | must ask a question | must contain |",
        "|---|---|---|---|---|---|",
    ]
    return "\n".join(header + [_table_row(case) for case in cases] + [""] + [_case_section(case) for case in cases])
