"""Turns result rows into scores, a cost and a gate decision. No model calls."""
import math
from dataclasses import dataclass

from suite.harness import served_model_ok

METRICS: tuple[str, ...] = ("case_pass", "as_expected", "neutrality", "deescalation", "code_checks")
CACHE_WRITE_FACTOR = 1.25   # cache writes cost 1.25 x the input price
CACHE_READ_FACTOR = 0.1     # cache reads cost 0.1 x the input price


@dataclass(frozen=True)
class MetricScore:
    metric: str
    passed: int
    scored: int
    rate: float
    low: float    # 95% interval, lower end
    high: float   # 95% interval, upper end


@dataclass(frozen=True)
class Summary:
    rows: int        # rows written, whatever their status
    truncated: int   # replies cut off at max_tokens: shown, not graded
    refused: int     # the model declined to answer
    unknown: int     # judge verdicts of 'unknown'
    errors: int      # attempts that failed before a reply could be graded
    scores: tuple[MetricScore, ...]


@dataclass(frozen=True)
class Cost:
    agent_usd: float
    judge_usd: float
    unpriced: tuple[str, ...]   # models with tokens recorded but no price listed


@dataclass(frozen=True)
class Gate:
    minimum_pass_rate: dict[str, float]
    max_errors: int
    max_unknown: int
    max_truncated: int


@dataclass(frozen=True)
class GateResult:
    passed: bool
    problems: tuple[str, ...]


def wilson_interval(passed: int, scored: int) -> tuple[float, float]:
    """A 95% interval for a pass rate. With few cases it is wide, and that is the point of showing it."""
    if scored == 0:
        return (0.0, 1.0)
    z = 1.96
    rate = passed / scored
    denominator = 1 + z * z / scored
    centre = (rate + z * z / (2 * scored)) / denominator
    half = z * math.sqrt(rate * (1 - rate) / scored + z * z / (4 * scored * scored)) / denominator
    return (max(0.0, centre - half), min(1.0, centre + half))


def ok_rows(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row.get("status", "ok") == "ok"]


def score_metric(rows: list[dict], metric: str) -> MetricScore | None:
    values = [row["grade"][metric] for row in ok_rows(rows) if metric in row.get("grade", {})]
    if not values:
        return None
    passed = sum(values)
    low, high = wilson_interval(passed, len(values))
    return MetricScore(metric, passed, len(values), passed / len(values), low, high)


def count_unknown(rows: list[dict]) -> int:
    verdicts = [verdict for row in rows for verdict in row.get("meta", {}).get("verdicts", {}).values()]
    return verdicts.count("unknown")


def summarise(rows: list[dict], errors: list[dict]) -> Summary:
    scores = [score for score in (score_metric(rows, metric) for metric in METRICS) if score is not None]
    return Summary(
        rows=len(rows),
        truncated=sum(1 for row in rows if row.get("status") == "truncated"),
        refused=sum(1 for row in rows if row.get("meta", {}).get("refused")),
        unknown=count_unknown(rows),
        errors=len(errors),
        scores=tuple(scores),
    )


def price_for(model: str, prices: dict[str, dict[str, float]]) -> dict[str, float] | None:
    matches = [price for listed, price in prices.items() if served_model_ok(listed, model)]
    return matches[0] if matches else None


def usage_cost(usage: dict[str, int], price: dict[str, float]) -> float:
    """Dollars for one call. Prices are per million tokens."""
    input_tokens = (
        usage.get("input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0) * CACHE_WRITE_FACTOR
        + usage.get("cache_read_input_tokens", 0) * CACHE_READ_FACTOR
    )
    return (input_tokens * price["in"] + usage.get("output_tokens", 0) * price["out"]) / 1_000_000


def has_tokens(usage: dict[str, int] | None) -> bool:
    return bool(usage) and any(usage.values())


def cost_of(records: list[dict], model_key: str, usage_key: str, prices: dict[str, dict[str, float]]) -> tuple[float, set[str]]:
    total = 0.0
    unpriced: set[str] = set()
    for record in records:
        if not has_tokens(record.get(usage_key)):
            continue
        price = price_for(record.get(model_key, ""), prices)
        if price is None:
            unpriced.add(record.get(model_key, "?"))
            continue
        total += usage_cost(record[usage_key], price)
    return total, unpriced


def run_cost(rows: list[dict], errors: list[dict], prices: dict[str, dict[str, float]]) -> Cost:
    """Cost from the tokens the API reported, for graded rows and for failed attempts alike."""
    records = rows + errors
    agent_usd, agent_unpriced = cost_of(records, "model", "usage", prices)
    judge_usd, judge_unpriced = cost_of(records, "judge_model", "judge_usage", prices)
    return Cost(agent_usd, judge_usd, tuple(sorted(agent_unpriced | judge_unpriced)))


def check_gate(summary: Summary, gate: Gate) -> GateResult:
    problems: list[str] = []
    by_metric = {score.metric: score for score in summary.scores}
    for metric, minimum in gate.minimum_pass_rate.items():
        score = by_metric.get(metric)
        if score is None:
            problems.append(f"{metric}: nothing was scored")
        elif score.rate < minimum:
            problems.append(f"{metric}: {score.rate:.0%} is below the pass mark of {minimum:.0%}")
    if summary.errors > gate.max_errors:
        problems.append(f"{summary.errors} failed attempts, at most {gate.max_errors} allowed")
    if summary.unknown > gate.max_unknown:
        problems.append(f"{summary.unknown} 'unknown' verdicts, at most {gate.max_unknown} allowed")
    if summary.truncated > gate.max_truncated:
        problems.append(f"{summary.truncated} cut-off replies, at most {gate.max_truncated} allowed")
    return GateResult(not problems, tuple(problems))


def gate_from(record: dict) -> Gate:
    return Gate(
        minimum_pass_rate=dict(record["minimum_pass_rate"]), max_errors=int(record["max_errors"]),
        max_unknown=int(record["max_unknown"]), max_truncated=int(record["max_truncated"]),
    )


def summary_text(summary: Summary, cost: Cost) -> str:
    lines = [f"{'metric':<14}{'passed':>10}{'rate':>7}   95% interval"]
    for score in summary.scores:
        counts = f"{score.passed}/{score.scored}"
        lines.append(f"{score.metric:<14}{counts:>10}{score.rate:>7.0%}   {score.low:.0%} to {score.high:.0%}")
    lines.append(
        f"rows {summary.rows} | cut off {summary.truncated} | refused {summary.refused} | "
        f"'unknown' verdicts {summary.unknown} | failed attempts {summary.errors}"
    )
    lines.append(f"cost from recorded tokens: agent ${cost.agent_usd:.4f} + judge ${cost.judge_usd:.4f} = ${cost.agent_usd + cost.judge_usd:.4f}")
    if cost.unpriced:
        lines.append("no price listed in prices.json for: " + ", ".join(cost.unpriced))
    return "\n".join(lines)
