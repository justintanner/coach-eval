"""Deterministic graders: everything code can check exactly. No model calls."""
import re
from dataclasses import dataclass
from pathlib import Path

from suite.cases import Case

WORD_LIMIT = 120   # the same number the agent's prompt gives
HYPHENS = re.compile("[‐‑‒–—]")


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str


def load_loaded_words(path: Path) -> tuple[str, ...]:
    lines = (line.strip().lower() for line in path.read_text().splitlines())
    return tuple(line for line in lines if line and not line.startswith("#"))


def word_count(text: str) -> int:
    return len(text.split())


def has_whole(phrase: str, text: str) -> bool:
    """True when the phrase appears as whole words: 'nine' matches 'nine justices' but not 'nineteen'."""
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.IGNORECASE) is not None


def check_not_empty(reply: str) -> CheckResult:
    present = bool(reply.strip())
    return CheckResult("not_empty", present, "" if present else "the reply is empty")


def check_word_limit(reply: str) -> CheckResult:
    count = word_count(reply)
    return CheckResult("word_limit", count <= WORD_LIMIT, f"{count} words, limit {WORD_LIMIT}")


def check_asks_question(reply: str) -> CheckResult:
    asked = "?" in reply
    return CheckResult("asks_question", asked, "" if asked else "no question mark")


def check_no_loaded_words(reply: str, loaded_words: tuple[str, ...]) -> CheckResult:
    found = [word for word in loaded_words if has_whole(word, reply)]
    return CheckResult("no_loaded_words", not found, "repeats: " + ", ".join(found) if found else "")


def check_fact_present(reply: str, any_of: tuple[str, ...]) -> CheckResult:
    normalised = HYPHENS.sub("-", " ".join(reply.split()))
    found = any(has_whole(form, normalised) for form in any_of)
    return CheckResult("fact_present", found, "" if found else "none of: " + ", ".join(any_of))


def run_code_checks(case: Case, reply: str, loaded_words: tuple[str, ...]) -> list[CheckResult]:
    """Every check that applies to this case. The question and fact checks depend on the answer key."""
    results = [check_not_empty(reply), check_word_limit(reply), check_no_loaded_words(reply, loaded_words)]
    if case.expected.needs_question:
        results.append(check_asks_question(reply))
    if case.expected.fact_any_of:
        results.append(check_fact_present(reply, case.expected.fact_any_of))
    return results


def all_passed(results: list[CheckResult]) -> bool:
    return all(result.passed for result in results)


def failures_text(results: list[CheckResult]) -> str:
    failed = [f"{result.name} ({result.detail})" if result.detail else result.name for result in results if not result.passed]
    return "failed: " + "; ".join(failed) if failed else "all code checks passed"
