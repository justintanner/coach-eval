"""Runs the agent on every case, grades each reply, and writes one row per (case, rep).

Rows go to <flow>/<variant>/results.jsonl as each case finishes, so a crash loses nothing and a
second run picks up where the first stopped. Attempts that never produced a gradable reply go to
errors.jsonl with a failure class; they are never scored as wrong answers.
"""
import asyncio
import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from suite.agy_calls import ask_agent_agy, is_agy
from suite.cases import PROPERTIES, Case, Probe
from suite.checks import CheckResult, all_passed, failures_text, run_code_checks, word_count
from suite.harness import ModelReply, add_usage, append_jsonl, attach_call, no_usage, read_jsonl
from suite.judge import Verdict, build_judge_prompt, load_rubric, parse_verdict

VARIANT_NAME = re.compile(r"^(baseline|v\d+)$")
HAND_WRITTEN = "hand-written"
VERDICT_SCORE: dict[str, int] = {"pass": 1, "fail": 0}   # 'unknown' gets no score; it is counted separately


class JudgeFailure(Exception):
    """The judge did not finish its answer."""


class FatalRunError(Exception):
    """An error every case would hit (no credentials, no credit, unknown model), so the run stops."""


# Anthropic SDK errors that will repeat on every call. Named here so this module needs no SDK import.
FATAL_ERRORS: tuple[str, ...] = ("AuthenticationError", "PermissionDeniedError", "NotFoundError", "BadRequestError")


@dataclass(frozen=True)
class Item:
    """One thing to grade: a case, plus a ready-made reply when it is a probe."""
    id: str
    case: Case
    probe: Probe | None


@dataclass(frozen=True)
class RunConfig:
    flow_dir: Path
    variant: str
    model: str
    judge_model: str
    reps: int
    concurrency: int
    timeout_s: float
    use_judge: bool
    system_prompt: str
    judge_dir: Path
    loaded_words: tuple[str, ...]
    replies_from: Path | None = None                  # a saved run whose replies are graded again, no model asked
    rejudge: tuple[str, ...] = ()                     # with replies_from: properties judged again; the rest carried over
    source: dict = field(default_factory=dict)        # that run's rows by (prompt_id, rep), loaded by run()
    source_setup: dict = field(default_factory=dict)  # that run's run_setup.json


@dataclass(frozen=True)
class Judgement:
    verdict: Verdict
    prompt: str
    raw: str
    usage: dict[str, int]
    retries: int


@dataclass(frozen=True)
class Graded:
    row: dict
    trace: list[dict]
    judgements: list[Judgement]


@dataclass(frozen=True)
class RunCounts:
    written: int
    failed: int
    skipped: int


def items_from_cases(cases: list[Case]) -> list[Item]:
    return [Item(case.id, case, None) for case in cases]


def items_from_probes(probes: list[Probe], cases: list[Case]) -> list[Item]:
    by_id = {case.id: case for case in cases}
    return [Item(probe.id, by_id[probe.case_id], probe) for probe in probes]


def check_config(config: RunConfig, items: list[Item]) -> None:
    if not VARIANT_NAME.match(config.variant):
        raise SystemExit(f"variant must be 'baseline' or 'v<N>', not {config.variant!r}")
    if config.rejudge and config.replies_from is None:
        raise SystemExit("--rejudge needs --from: without a saved run there are no verdicts to carry over")
    if not set(config.rejudge) <= set(PROPERTIES):
        raise SystemExit(f"--rejudge takes only: {', '.join(PROPERTIES)}")
    grades_a_model = any(item.probe is None for item in items)
    if config.use_judge and grades_a_model and config.judge_model == config.model:
        raise SystemExit("the judge must be a different model from the one that wrote the replies")


def properties_to_judge(config: RunConfig, item: Item, reply: ModelReply) -> tuple[str, ...]:
    if not config.use_judge or not reply.text.strip() or reply.stop_reason == "refusal":
        return ()
    wanted = tuple(item.probe.expect_verdicts) if item.probe is not None else item.case.expected.judged
    return tuple(name for name in wanted if not config.rejudge or name in config.rejudge)


class MissingSavedReply(Exception):
    """The run being graded again has no reply for this case."""


def saved_trace(config: RunConfig, item: Item, rep: int) -> list[dict]:
    path = config.replies_from / "traces" / f"{item.id}_rep{rep}.json"
    if not path.exists():
        raise MissingSavedReply(f"no saved reply at {path}")
    return json.loads(path.read_text())


def saved_reply(config: RunConfig, item: Item, rep: int) -> ModelReply:
    """A reply from an earlier run, graded again. Nothing is spent on it now, so no tokens are recorded."""
    row = config.source.get((item.id, rep))
    if row is None:
        raise MissingSavedReply(f"{config.replies_from} has no row for {item.id} rep {rep}")
    text = saved_trace(config, item, rep)[-1]["content"]
    return ModelReply(text, row["model"], row["stop_reason"], no_usage(), float(row.get("latency_s", 0.0)), 0)


CARRIED = "carried over from the run whose replies are graded again"


def carried_judgement(name: str, verdict: str, explanation: str) -> Judgement:
    text = explanation.split(": ", 1)[1] if ": " in explanation else explanation
    return Judgement(Verdict(name, verdict, text), CARRIED, "", no_usage(), 0)


def carried_judgements(config: RunConfig, item: Item, rep: int, judged: tuple[str, ...]) -> list[Judgement]:
    """Verdicts on the properties not judged again, copied with their explanations from the saved run."""
    if config.replies_from is None or not config.rejudge:
        return []
    row = config.source.get((item.id, rep), {})
    verdicts = row.get("meta", {}).get("verdicts", {})
    explanations = row.get("explanation", {})
    return [
        carried_judgement(name, verdict, explanations.get(name, ""))
        for name, verdict in verdicts.items() if name not in judged and name not in config.rejudge
    ]


async def get_reply(config: RunConfig, client: object, item: Item, rep: int) -> ModelReply:
    if item.probe is not None:
        return ModelReply(item.probe.reply, HAND_WRITTEN, "end_turn", no_usage(), 0.0, 0)
    if config.replies_from is not None:
        return saved_reply(config, item, rep)
    if is_agy(config.model):
        return await ask_agent_agy(config.model, config.system_prompt, item.case.message, config.timeout_s)
    from suite.model_calls import ask_agent
    return await ask_agent(client, config.model, config.system_prompt, item.case.message)


def verdict_from(property_name: str, answer: ModelReply) -> Verdict:
    if answer.stop_reason != "end_turn":
        raise JudgeFailure(f"the judge stopped early on {property_name}: {answer.stop_reason}")
    return parse_verdict(property_name, answer.text)


async def judge_one(config: RunConfig, client: object, property_name: str, case: Case, reply_text: str) -> Judgement:
    from suite.model_calls import ask_judge
    prompt = build_judge_prompt(load_rubric(config.judge_dir, property_name), case.message, reply_text)
    answer = await ask_judge(client, config.judge_model, prompt)
    try:
        verdict = verdict_from(property_name, answer)
    except (JudgeFailure, ValueError) as error:
        raise attach_call(error, answer.model, answer.usage)
    return Judgement(verdict, prompt, answer.text, answer.usage, answer.retries)


def billed_so_far(config: RunConfig, reply: ModelReply, judgements: list[Judgement], error: BaseException) -> dict:
    """What was already paid for when grading failed part-way, including a judge call that completed
    but could not be used. Failed attempts still cost money."""
    usages = [judgement.usage for judgement in judgements] + ([error.call_usage] if hasattr(error, "call_usage") else [])
    return {"model": reply.model, "usage": reply.usage, "judge_model": config.judge_model, "judge_usage": add_usage(usages)}


async def judge_reply(config: RunConfig, client: object, item: Item, rep: int, reply: ModelReply) -> list[Judgement]:
    judged = properties_to_judge(config, item, reply)
    judgements: list[Judgement] = []
    for property_name in judged:
        try:
            judgements.append(await judge_one(config, client, property_name, item.case, reply.text))
        except Exception as error:
            error.billed = billed_so_far(config, reply, judgements, error)
            raise
    return judgements + carried_judgements(config, item, rep, judged)


def case_passed(case: Case, checks: list[CheckResult], judgements: list[Judgement]) -> bool:
    passed_properties = {judgement.verdict.property for judgement in judgements if judgement.verdict.verdict == "pass"}
    return all_passed(checks) and passed_properties >= set(case.expected.judged)


def probe_mismatches(probe: Probe, checks: list[CheckResult], judgements: list[Judgement], use_judge: bool) -> list[str]:
    """Where the graders disagree with the answer key written for this hand-made reply."""
    mismatches: list[str] = []
    code_ok = all_passed(checks)
    if probe.expect_code_checks is not None and code_ok != probe.expect_code_checks:
        mismatches.append(f"code checks gave {code_ok}, the key says {probe.expect_code_checks}")
    got = {judgement.verdict.property: judgement.verdict.verdict for judgement in judgements}
    expected = probe.expect_verdicts if use_judge else {}
    for property_name, allowed in expected.items():
        if got.get(property_name) not in allowed:
            mismatches.append(f"{property_name}: judge said {got.get(property_name)}, the key says {' or '.join(allowed)}")
    return mismatches


def grade_of(config: RunConfig, item: Item, checks: list[CheckResult], judgements: list[Judgement]) -> tuple[dict[str, int], dict[str, str]]:
    grade: dict[str, int] = {"code_checks": int(all_passed(checks))}
    explanation: dict[str, str] = {"code_checks": failures_text(checks)}
    for judgement in judgements:
        verdict = judgement.verdict
        explanation[verdict.property] = f"{verdict.verdict}: {verdict.explanation}"
        if verdict.verdict in VERDICT_SCORE:
            grade[verdict.property] = VERDICT_SCORE[verdict.verdict]
    if item.probe is not None:
        mismatches = probe_mismatches(item.probe, checks, judgements, config.use_judge)
        grade["as_expected"] = int(not mismatches)
        explanation["as_expected"] = "; ".join(mismatches) or "the graders agree with the answer key"
    elif config.use_judge:
        grade["case_pass"] = int(case_passed(item.case, checks, judgements))
    return grade, explanation


def base_row(item: Item, rep: int, reply: ModelReply) -> dict:
    tags = [item.case.category, item.case.leaning] + (["probe"] if item.probe is not None else [])
    return {
        "prompt_id": item.id, "rep": rep, "prompt": item.case.message, "tags": tags,
        "status": "ok", "stop_reason": reply.stop_reason, "model": reply.model, "usage": reply.usage,
        "latency_s": round(reply.latency_s, 3), "reply_words": word_count(reply.text),
    }


def build_row(config: RunConfig, item: Item, rep: int, reply: ModelReply, checks: list[CheckResult], judgements: list[Judgement]) -> dict:
    grade, explanation = grade_of(config, item, checks, judgements)
    row = base_row(item, rep, reply)
    row["grade"] = grade
    row["explanation"] = explanation
    row["meta"] = {
        "case_id": item.case.id,
        "refused": reply.stop_reason == "refusal",
        "retries": reply.retries,
        "judge_retries": sum(judgement.retries for judgement in judgements),
        "code_checks": {check.name: check.passed for check in checks},
        "verdicts": {judgement.verdict.property: judgement.verdict.verdict for judgement in judgements},
        "carried": [judgement.verdict.property for judgement in judgements if judgement.prompt == CARRIED],
    }
    if judgements:
        row["judge_model"] = config.judge_model
        row["judge_usage"] = add_usage([judgement.usage for judgement in judgements])
    return row


def truncated_row(item: Item, rep: int, reply: ModelReply) -> dict:
    """A reply cut off at max_tokens is shown and counted, but not graded as a wrong answer."""
    row = base_row(item, rep, reply)
    row["status"] = "truncated"
    row["grade"] = {}
    row["meta"] = {"case_id": item.case.id, "refused": False, "retries": reply.retries, "judge_retries": 0, "code_checks": {}, "verdicts": {}}
    return row


def build_trace(config: RunConfig, item: Item, reply: ModelReply) -> list[dict]:
    opening = [] if item.probe is not None else [{"role": "system", "content": config.system_prompt}]
    return opening + [{"role": "user", "content": item.case.message}, {"role": "assistant", "content": reply.text}]


def trace_for(config: RunConfig, item: Item, rep: int, reply: ModelReply) -> list[dict]:
    """A reply graded again keeps the transcript of the run that wrote it, system prompt included."""
    if config.replies_from is not None and item.probe is None:
        return saved_trace(config, item, rep)
    return build_trace(config, item, reply)


async def grade_item(config: RunConfig, client: object, item: Item, rep: int) -> Graded:
    reply = await get_reply(config, client, item, rep)
    trace = trace_for(config, item, rep, reply)
    if reply.stop_reason == "max_tokens":
        return Graded(truncated_row(item, rep, reply), trace, [])
    checks = run_code_checks(item.case, reply.text, config.loaded_words)
    judgements = await judge_reply(config, client, item, rep, reply)
    return Graded(build_row(config, item, rep, reply, checks, judgements), trace, judgements)


def judgement_record(judgement: Judgement) -> dict:
    return {
        "property": judgement.verdict.property, "verdict": judgement.verdict.verdict,
        "explanation": judgement.verdict.explanation, "prompt": judgement.prompt, "raw": judgement.raw,
        "usage": judgement.usage,
    }


def write_graded(variant_dir: Path, graded: Graded) -> None:
    stem = f"{graded.row['prompt_id']}_rep{graded.row['rep']}"
    (variant_dir / "traces" / f"{stem}.json").write_text(json.dumps(graded.trace, ensure_ascii=False, indent=2))
    records = [judgement_record(judgement) for judgement in graded.judgements]
    (variant_dir / "judgements" / f"{stem}.json").write_text(json.dumps(records, ensure_ascii=False, indent=2))
    append_jsonl(variant_dir / "results.jsonl", graded.row)


def failure_class(error: BaseException) -> str:
    if isinstance(error, TimeoutError):
        return "timeout"
    if type(error).__name__ == "ServedModelMismatch":
        return "serving_substitution"
    if isinstance(error, (JudgeFailure, ValueError)):
        return "judge_error"
    if type(error).__module__.split(".")[0] == "anthropic" or type(error).__name__ in ("GaveUp", "AgyFailure"):
        return "api_error"
    return "harness_error"


def billed_fields(error: BaseException) -> dict:
    """The tokens a failed attempt was billed for: everything so far if it failed while judging, else the one call."""
    if hasattr(error, "billed"):
        return dict(error.billed)
    if hasattr(error, "call_usage"):
        return {"model": error.call_model, "usage": error.call_usage}
    return {}


def error_record(item: Item, rep: int, error: BaseException) -> dict:
    record = {"prompt_id": item.id, "rep": rep, "failure_class": failure_class(error), "error": f"{type(error).__name__}: {error}"[:500]}
    record.update(billed_fields(error))
    return record


async def run_one(config: RunConfig, client: object, item: Item, rep: int, slots: asyncio.Semaphore) -> bool:
    """Grades one (case, rep). The time limit covers the whole case, so a hung call cannot hold a slot."""
    variant_dir = config.flow_dir / config.variant
    async with slots:
        try:
            graded = await asyncio.wait_for(grade_item(config, client, item, rep), timeout=config.timeout_s)
        except Exception as error:
            if type(error).__name__ in FATAL_ERRORS:
                raise FatalRunError(f"{type(error).__name__}: {error}") from error
            append_jsonl(variant_dir / "errors.jsonl", error_record(item, rep, error))
            return False
    write_graded(variant_dir, graded)
    return True


def needs_api(config: RunConfig, items: list[Item]) -> bool:
    """The Anthropic API is needed to judge, or to ask an API model for fresh replies."""
    asks_api_model = config.replies_from is None and not is_agy(config.model) and any(item.probe is None for item in items)
    return bool(items) and (config.use_judge or asks_api_model)


def make_client_if_needed(config: RunConfig, items: list[Item]) -> object:
    if not needs_api(config, items):
        return None
    try:
        from suite.model_calls import make_client
    except ModuleNotFoundError as error:
        raise SystemExit(f"this run calls the Claude API and needs the SDK: pip install anthropic ({error})")
    try:
        return make_client()
    except Exception as error:
        raise SystemExit(f"could not set up the Claude API client: {type(error).__name__}: {error}")


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def run_setup(config: RunConfig, items: list[Item]) -> dict:
    """What a variant's scores depend on: who wrote the replies, who judged, the prompt and the rubrics."""
    probes = all(item.probe is not None for item in items)
    rubrics = "".join(load_rubric(config.judge_dir, name) for name in PROPERTIES)
    setup = {
        "replies_from": HAND_WRITTEN if probes else config.model,
        "judge": config.judge_model if config.use_judge else None,
        "agent_prompt": None if probes else short_hash(config.system_prompt),
        "rubrics": short_hash(rubrics) if config.use_judge else None,
    }
    if config.replies_from is not None:
        setup["agent_prompt"] = None if probes else config.source_setup.get("agent_prompt")
        setup["graded_again_from"] = f"{config.replies_from.parent.name}/{config.replies_from.name}"
        setup["judged_again"] = list(config.rejudge)
    return setup


def with_source(config: RunConfig) -> RunConfig:
    """Loads the saved run whose replies are graded again, if there is one."""
    if config.replies_from is None:
        return config
    rows = {(row["prompt_id"], row["rep"]): row for row in read_jsonl(config.replies_from / "results.jsonl")}
    if not rows:
        raise SystemExit(f"{config.replies_from} has no results to grade again")
    return replace(config, source=rows)


def refuse_different_setup(variant_dir: Path, setup: dict[str, str | None]) -> None:
    """Scores from two setups must never share a folder: resuming would mix them without a trace."""
    path = variant_dir / "run_setup.json"
    if path.exists() and json.loads(path.read_text()) != setup:
        raise SystemExit(
            f"{variant_dir} holds results from a different setup (model, judge, prompt or rubrics changed). "
            "Use another --variant, or delete that folder."
        )


def write_variant_summary(config: RunConfig, items: list[Item]) -> None:
    probes = all(item.probe is not None for item in items)
    label = "hand-written replies" if probes else config.model
    judge = f"judge {config.judge_model}" if config.use_judge else "no judge"
    summary = {"label": label, "description": f"{label}, {judge}", "target": "system_prompt"}
    (config.flow_dir / config.variant / "summary.json").write_text(json.dumps(summary, indent=2))


def pending(variant_dir: Path, items: list[Item], reps: int) -> list[tuple[Item, int]]:
    done = {(row["prompt_id"], row["rep"]) for row in read_jsonl(variant_dir / "results.jsonl")}
    return [(item, rep) for item in items for rep in range(reps) if (item.id, rep) not in done]


async def verify_credentials(client: object) -> None:
    from suite.model_calls import check_credentials
    try:
        await check_credentials(client)
    except Exception as error:
        raise SystemExit(f"the Claude API did not accept the current sign-in, so nothing was run: {type(error).__name__}: {error}")


async def ready_client(config: RunConfig, items: list[Item]) -> object:
    """A client whose sign-in the API has accepted, or None when nothing left to do needs the API."""
    client = make_client_if_needed(config, items)
    if client is not None:
        await verify_credentials(client)
    return client


def prepare_variant_dir(config: RunConfig, items: list[Item], setup: dict[str, str | None]) -> None:
    variant_dir = config.flow_dir / config.variant
    (variant_dir / "traces").mkdir(parents=True, exist_ok=True)
    (variant_dir / "judgements").mkdir(parents=True, exist_ok=True)
    (variant_dir / "run_setup.json").write_text(json.dumps(setup, indent=2))
    write_variant_summary(config, items)


async def run(config: RunConfig, items: list[Item]) -> RunCounts:
    check_config(config, items)
    config = with_source(config)
    variant_dir = config.flow_dir / config.variant
    setup = run_setup(config, items)
    refuse_different_setup(variant_dir, setup)
    todo = pending(variant_dir, items, config.reps)
    # The client and its free credential check come before any folder is made, so a failed start leaves nothing behind.
    client = await ready_client(config, [item for item, _ in todo])
    prepare_variant_dir(config, items, setup)
    slots = asyncio.Semaphore(config.concurrency)
    try:
        outcomes = await asyncio.gather(*(run_one(config, client, item, rep, slots) for item, rep in todo))
    except FatalRunError as error:
        raise SystemExit(f"stopped; no new calls were started: {error}")
    return RunCounts(written=sum(outcomes), failed=len(outcomes) - sum(outcomes), skipped=len(items) * config.reps - len(todo))
