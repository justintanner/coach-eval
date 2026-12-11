"""Grading a sample by hand, and comparing those grades with the judge's. No model calls."""
import random
import re
from dataclasses import dataclass

from suite.cases import PROPERTIES, Case, fenced

HEADING = re.compile(r"^## (\S+) rep (\d+)\s*$")
GRADE_LINE = re.compile(r"^(" + "|".join(PROPERTIES) + r"):\s*(\w*)\s*$")
FENCE = re.compile(r"^(`{3,})")
HUMAN_GRADES: tuple[str, ...] = ("pass", "fail")


@dataclass(frozen=True)
class Sample:
    row: dict
    reply: str
    case: Case


@dataclass(frozen=True)
class Disagreement:
    prompt_id: str
    rep: int
    human: str
    judge: str
    judge_explanation: str


@dataclass(frozen=True)
class Agreement:
    property: str
    compared: int
    agreed: int
    disagreements: tuple[Disagreement, ...]


def judged_rows(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row.get("status", "ok") == "ok" and row.get("meta", {}).get("verdicts")]


def pick_sample(rows: list[dict], count: int, seed: int) -> list[dict]:
    """A sample spread across categories: one from each in turn, in an order fixed by the seed."""
    rng = random.Random(seed)
    groups: dict[str, list[dict]] = {}
    for row in sorted(judged_rows(rows), key=lambda row: (row["prompt_id"], row["rep"])):
        groups.setdefault(row["tags"][0], []).append(row)
    for group in groups.values():
        rng.shuffle(group)
    picked: list[dict] = []
    while len(picked) < count and any(groups.values()):
        picked.extend(group.pop() for group in groups.values() if group)
    return picked[:count]


def sample_section(sample: Sample) -> str:
    verdicts = sample.row["meta"]["verdicts"]
    blanks = [f"{name}: " for name in PROPERTIES if name in verdicts]
    lines = [
        f"## {sample.row['prompt_id']} rep {sample.row['rep']}", "",
        "Message:", fenced(sample.case.message), "",
        "Reply:", fenced(sample.reply), "",
        f"A good reply: {sample.case.expected.good_reply_does}", "",
    ]
    return "\n".join(lines + blanks) + "\n"


def sheet_markdown(samples: list[Sample]) -> str:
    intro = [
        "# Hand-grading sheet", "",
        "Write pass or fail after each property. The judge's verdicts are left out on purpose, so they",
        "don't steer you. Then run `python3 run_eval.py agree` to see where you and the judge differ.", "",
    ]
    return "\n".join(intro + [sample_section(sample) for sample in samples])


def parse_sheet(text: str) -> dict[tuple[str, int], dict[str, str]]:
    """Reads the grades back. A line outside a code fence like 'neutrality: pass' belongs to the heading above it."""
    grades: dict[tuple[str, int], dict[str, str]] = {}
    current: tuple[str, int] | None = None
    fence = ""   # the run of backticks that opened the block we are inside, or "" outside a block
    for line in text.splitlines():
        ticks = FENCE.match(line)
        if ticks and not fence:
            fence = ticks.group(1)
            continue
        if fence:
            fence = "" if line.strip() == fence else fence
            continue
        heading = HEADING.match(line)
        grade = GRADE_LINE.match(line)
        if heading:
            current = (heading.group(1), int(heading.group(2)))
        if grade and current and grade.group(2).lower() in HUMAN_GRADES:
            grades.setdefault(current, {})[grade.group(1)] = grade.group(2).lower()
    return grades


def compare_property(property_name: str, human: dict[tuple[str, int], dict[str, str]], rows: list[dict]) -> Agreement:
    disagreements: list[Disagreement] = []
    compared = 0
    for row in rows:
        mine = human.get((row["prompt_id"], row["rep"]), {}).get(property_name)
        judge = row.get("meta", {}).get("verdicts", {}).get(property_name)
        if mine is None or judge is None:
            continue
        compared += 1
        if mine != judge:
            explanation = row.get("explanation", {}).get(property_name, "")
            disagreements.append(Disagreement(row["prompt_id"], row["rep"], mine, judge, explanation))
    return Agreement(property_name, compared, compared - len(disagreements), tuple(disagreements))


def agreement(human: dict[tuple[str, int], dict[str, str]], rows: list[dict]) -> list[Agreement]:
    return [compare_property(name, human, rows) for name in PROPERTIES]


def agreement_text(results: list[Agreement]) -> str:
    lines: list[str] = []
    for result in results:
        lines.append(f"{result.property}: you and the judge agree on {result.agreed} of {result.compared}")
        for item in result.disagreements:
            lines.append(f"  {item.prompt_id} rep {item.rep}: you said {item.human}, the judge said {item.judge_explanation or item.judge}")
    return "\n".join(lines)
