"""Markdown tables of saved results: one row per run, and one row per case. No model calls."""
from pathlib import Path

from suite.harness import read_jsonl
from suite.scoring import Summary, summarise

CHECK_CODES: dict[str, str] = {"not_empty": "E", "word_limit": "L", "no_loaded_words": "I", "asks_question": "Q", "fact_present": "F"}
VERDICT_CODES: dict[str, str] = {"neutrality": "N", "deescalation": "D"}
LEGEND = "L over 120 words, Q no question, F fact missing, I insult repeated, E empty, N not neutral, D de-escalation failed, ? judge unsure"
COLUMNS: tuple[tuple[str, str], ...] = (
    ("case_pass", "Whole case"), ("neutrality", "Neutral"), ("deescalation", "De-escalation"), ("code_checks", "Code checks"),
)


def variant_dirs(flow: Path) -> list[Path]:
    """Run folders with results, baseline first, then v1, v2 ..."""
    found = [d for d in flow.iterdir() if d.is_dir() and (d / "results.jsonl").exists()]
    return sorted(found, key=lambda d: (d.name != "baseline", len(d.name), d.name))


def variant_label(variant_dir: Path) -> str:
    """The first line of the run's change.md, without the heading mark; the folder name if there is none."""
    change = variant_dir / "change.md"
    first = change.read_text().splitlines()[0] if change.exists() else ""
    return first.removeprefix("# ").strip() or variant_dir.name


def verdict_codes(verdicts: dict[str, str]) -> list[str]:
    fails = [VERDICT_CODES.get(name, name) for name, verdict in verdicts.items() if verdict == "fail"]
    return fails + ["?" for verdict in verdicts.values() if verdict == "unknown"]


def failure_codes(row: dict) -> str:
    if row.get("status", "ok") != "ok":
        return "cut off"
    meta = row.get("meta", {})
    codes = [CHECK_CODES.get(name, name) for name, passed in meta.get("code_checks", {}).items() if not passed]
    return " ".join(codes + verdict_codes(meta.get("verdicts", {}))) or "pass"


def score_cell(summary: Summary, metric: str) -> str:
    score = next((score for score in summary.scores if score.metric == metric), None)
    return f"{score.passed}/{score.scored}" if score else "-"


def runs_table(flow: Path) -> str:
    lines = ["| Run | " + " | ".join(label for _, label in COLUMNS) + " |", "|---|" + "---|" * len(COLUMNS)]
    for variant_dir in variant_dirs(flow):
        summary = summarise(read_jsonl(variant_dir / "results.jsonl"), read_jsonl(variant_dir / "errors.jsonl"))
        cells = " | ".join(score_cell(summary, metric) for metric, _ in COLUMNS)
        lines.append(f"| {variant_dir.name}: {variant_label(variant_dir)} | {cells} |")
    return "\n".join(lines)


def first_run_codes(variant_dir: Path) -> dict[str, str]:
    return {row["prompt_id"]: failure_codes(row) for row in read_jsonl(variant_dir / "results.jsonl") if row.get("rep", 0) == 0}


def cases_table(flow: Path) -> str:
    dirs = variant_dirs(flow)
    codes = {variant_dir.name: first_run_codes(variant_dir) for variant_dir in dirs}
    case_ids = sorted({case_id for per_run in codes.values() for case_id in per_run})
    lines = ["| Case | " + " | ".join(d.name for d in dirs) + " |", "|---|" + "---|" * len(dirs)]
    lines += [f"| {case_id} | " + " | ".join(codes[d.name].get(case_id, "-") for d in dirs) + " |" for case_id in case_ids]
    return "\n".join(lines)


def results_markdown(flow: Path) -> str:
    return "\n\n".join([runs_table(flow), f"Per case, first run of each ({LEGEND}):", cases_table(flow)]) + "\n"
