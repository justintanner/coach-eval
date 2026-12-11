"""Small helpers the runner and the model calls share. No model calls here."""
import json
import random
import re
from dataclasses import dataclass
from pathlib import Path

USAGE_FIELDS: tuple[str, ...] = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
SNAPSHOT_SUFFIX = re.compile(r"^[-@]\d{4}-?\d{2}-?\d{2}$")


@dataclass(frozen=True)
class ModelReply:
    text: str
    model: str            # the model the API says answered, not the one asked for
    stop_reason: str
    usage: dict[str, int]
    latency_s: float      # the successful attempt only; waits between retries are not counted
    retries: int


def no_usage() -> dict[str, int]:
    return {name: 0 for name in USAGE_FIELDS}


def add_usage(usages: list[dict[str, int]]) -> dict[str, int]:
    return {name: sum(usage.get(name, 0) for usage in usages) for name in USAGE_FIELDS}


def served_model_ok(requested: str, served: str) -> bool:
    """The served model must be the one requested, or that id with a dated snapshot suffix."""
    if served == requested:
        return True
    return served.startswith(requested) and bool(SNAPSHOT_SUFFIX.match(served[len(requested):]))


def backoff_seconds(attempt: int, rng: random.Random) -> float:
    """Exponential wait with jitter: about 1 s, 2 s, 4 s ... capped at 60 s, each times 0.5 to 1.5."""
    return min(60.0, 2.0 ** attempt) * (0.5 + rng.random())


def attach_call(error: Exception, model: str, usage: dict[str, int]) -> Exception:
    """Marks an error raised after a call completed, so the tokens that call was billed for are still counted."""
    error.call_model = model
    error.call_usage = usage
    return error


def append_jsonl(path: Path, record: dict) -> None:
    with path.open("a") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
