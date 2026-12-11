#!/usr/bin/env python3
"""Command line for the eval suite. Run `python3 run_eval.py --help` for the commands.

Only `run` can call the Claude API, and only when it needs a model: `run --probes --no-judge`
is free. Everything else reads files.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

from suite.cases import Case, cases_markdown, load_cases, load_probes
from suite.checks import load_loaded_words
from suite.handgrade import Sample, agreement, agreement_text, parse_sheet, pick_sample, sheet_markdown
from suite.harness import read_jsonl
from suite.runner import Item, RunConfig, items_from_cases, items_from_probes, run
from suite.scoring import check_gate, gate_from, run_cost, summarise, summary_text
from suite.table import results_markdown

ROOT = Path(__file__).parent
MODERATOR_FLOW = "evals/moderator"
JUDGE_CHECK_FLOW = "evals/judge_check"


def all_cases() -> list[Case]:
    return load_cases(ROOT / "golden.json")


def flow_dir(args: argparse.Namespace) -> Path:
    return ROOT / (args.flow or (JUDGE_CHECK_FLOW if getattr(args, "probes", False) else MODERATOR_FLOW))


def chosen_items(args: argparse.Namespace) -> list[Item]:
    cases = all_cases()
    items = items_from_probes(load_probes(ROOT / "judge" / "probes.json", cases), cases) if args.probes else items_from_cases(cases)
    wanted = set(args.only.split(",")) if args.only else None
    chosen = [item for item in items if wanted is None or item.id in wanted]
    if wanted and len(chosen) != len(wanted):
        raise SystemExit(f"--only names ids that do not exist: {sorted(wanted - {item.id for item in chosen})}")
    return chosen


def print_summary(args: argparse.Namespace) -> int:
    """Prints the scores and cost of one variant. Returns the number of rows found."""
    variant_dir = flow_dir(args) / args.variant
    rows = read_jsonl(variant_dir / "results.jsonl")
    errors = read_jsonl(variant_dir / "errors.jsonl")
    prices = json.loads((ROOT / "prices.json").read_text())["per_million_tokens"]
    print(f"{variant_dir.relative_to(ROOT)}")
    print(summary_text(summarise(rows, errors), run_cost(rows, errors, prices)))
    return len(rows)


def command_cases(args: argparse.Namespace) -> int:
    (ROOT / "cases.md").write_text(cases_markdown(all_cases()))
    print(f"wrote {ROOT / 'cases.md'}")
    return 0


def saved_setup(args: argparse.Namespace) -> dict:
    """The setup of the run named by --from, whose replies are graded again."""
    if not args.from_dir:
        return {}
    return json.loads((ROOT / args.from_dir / "run_setup.json").read_text())


def command_run(args: argparse.Namespace) -> int:
    saved = saved_setup(args)
    config = RunConfig(
        flow_dir=flow_dir(args), variant=args.variant, model=saved.get("replies_from", args.model), judge_model=args.judge,
        reps=args.reps, concurrency=args.concurrency, timeout_s=args.timeout_s, use_judge=not args.no_judge,
        system_prompt=(ROOT / args.prompt).read_text().strip(),
        judge_dir=ROOT / "judge", loaded_words=load_loaded_words(ROOT / "loaded_words.txt"),
        replies_from=ROOT / args.from_dir if args.from_dir else None,
        rejudge=tuple(name for name in (args.rejudge or "").split(",") if name),
        source_setup=saved,
    )
    counts = asyncio.run(run(config, chosen_items(args)))
    print(f"graded {counts.written}, failed {counts.failed}, already done {counts.skipped}", file=sys.stderr)
    print_summary(args)
    return 0


def command_table(args: argparse.Namespace) -> int:
    print(results_markdown(flow_dir(args)), end="")
    return 0


def command_summary(args: argparse.Namespace) -> int:
    return 0 if print_summary(args) else 1


def command_gate(args: argparse.Namespace) -> int:
    """The eval gate: exit code 1 when the run is below a pass mark in gate.json."""
    flow = flow_dir(args)
    variant_dir = flow / args.variant
    print_summary(args)
    gate = gate_from(json.loads((ROOT / "gate.json").read_text())[flow.name])
    result = check_gate(summarise(read_jsonl(variant_dir / "results.jsonl"), read_jsonl(variant_dir / "errors.jsonl")), gate)
    print("GATE PASSED" if result.passed else "GATE FAILED\n" + "\n".join(f"  {problem}" for problem in result.problems))
    return 0 if result.passed else 1


def sample_from(row: dict, variant_dir: Path, cases_by_id: dict[str, Case]) -> Sample:
    trace = json.loads((variant_dir / "traces" / f"{row['prompt_id']}_rep{row['rep']}.json").read_text())
    return Sample(row, trace[-1]["content"], cases_by_id[row["meta"]["case_id"]])


def command_sheet(args: argparse.Namespace) -> int:
    variant_dir = flow_dir(args) / args.variant
    cases_by_id = {case.id: case for case in all_cases()}
    rows = pick_sample(read_jsonl(variant_dir / "results.jsonl"), args.count, args.seed)
    if not rows:
        raise SystemExit("no judged rows to sample yet: run the eval with the judge first")
    sheet = variant_dir / "hand_grading.md"
    if sheet.exists() and not args.overwrite:
        raise SystemExit(f"{sheet} exists and may hold your grades; pass --overwrite to replace it")
    sheet.write_text(sheet_markdown([sample_from(row, variant_dir, cases_by_id) for row in rows]))
    print(f"wrote {sheet}")
    return 0


def command_agree(args: argparse.Namespace) -> int:
    variant_dir = flow_dir(args) / args.variant
    human = parse_sheet((variant_dir / "hand_grading.md").read_text())
    if not human:
        raise SystemExit("no grades found in the sheet yet: write pass or fail after each property")
    print(agreement_text(agreement(human, read_jsonl(variant_dir / "results.jsonl"))))
    return 0


def add_target(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--flow", help=f"results folder; default {MODERATOR_FLOW}, or {JUDGE_CHECK_FLOW} with --probes")
    parser.add_argument("--variant", default="baseline", help="'baseline' or v1, v2 ... (one folder per model or prompt version)")
    parser.add_argument("--probes", action="store_true", help="use the hand-written replies in judge/probes.json")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("cases", help="write cases.md, the whole labeled set on one page").set_defaults(run=command_cases)

    run_parser = commands.add_parser("run", help="run the agent on the cases and grade the replies (calls the API)")
    add_target(run_parser)
    run_parser.add_argument("--model", default="claude-haiku-5-5", help="the model under test")
    run_parser.add_argument("--judge", default="claude-sonnet-5", help="the judge; never the model under test")
    run_parser.add_argument("--prompt", default="agent/system_prompt.md", help="the coach's system prompt file")
    run_parser.add_argument("--from", dest="from_dir", help="grade again the saved replies of this run folder (e.g. evals/moderator/v3); no model is asked")
    run_parser.add_argument("--rejudge", help="with --from: comma-separated properties to judge again; the other verdicts are carried over")
    run_parser.add_argument("--reps", type=int, default=1, help="times to run each case")
    run_parser.add_argument("--concurrency", type=int, default=4, help="cases in flight at once")
    run_parser.add_argument("--timeout-s", type=float, default=180.0, help="time limit for one whole case")
    run_parser.add_argument("--no-judge", action="store_true", help="code checks only")
    run_parser.add_argument("--only", help="comma-separated ids, for a small first run")
    run_parser.set_defaults(run=command_run)

    for name, handler, text in (
        ("summary", command_summary, "print the scores and cost of a variant"),
        ("gate", command_gate, "print the scores and exit 1 if below the pass marks in gate.json"),
        ("agree", command_agree, "compare your hand grades with the judge's verdicts"),
        ("table", command_table, "print markdown tables of every run in a results folder"),
    ):
        sub = commands.add_parser(name, help=text)
        add_target(sub)
        sub.set_defaults(run=handler)

    sheet_parser = commands.add_parser("sheet", help="write hand_grading.md with a sample of replies to grade yourself")
    add_target(sheet_parser)
    sheet_parser.add_argument("--count", type=int, default=6)
    sheet_parser.add_argument("--seed", type=int, default=1)
    sheet_parser.add_argument("--overwrite", action="store_true")
    sheet_parser.set_defaults(run=command_sheet)
    return parser


if __name__ == "__main__":
    arguments = build_parser().parse_args()
    sys.exit(arguments.run(arguments))
