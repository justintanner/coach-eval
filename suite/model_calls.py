"""Every call to the Claude API lives here: the agent under test and the judge.

Credentials come from the environment (ANTHROPIC_API_KEY, or an `ant auth login` profile).
Nothing in this project reads, prints or stores a key.
"""
from __future__ import annotations

import asyncio
import random
import time

import anthropic

from suite.harness import ModelReply, USAGE_FIELDS, attach_call, backoff_seconds, served_model_ok
from suite.judge import JUDGE_SCHEMA

# Thinking is on by default on the 5.5 models and counts towards max_tokens, so leave room for it.
AGENT_MAX_TOKENS = 4096
JUDGE_MAX_TOKENS = 4096
MAX_ATTEMPTS = 5


class ServedModelMismatch(Exception):
    """The API answered with a different model from the one requested."""


class GaveUp(Exception):
    """Every attempt hit a transient error (rate limit, overload, network)."""


def make_client() -> anthropic.AsyncAnthropic:
    # The SDK's own retries are off: create_with_backoff retries instead, so each retry is counted.
    return anthropic.AsyncAnthropic(max_retries=0)


def is_transient(error: Exception) -> bool:
    if isinstance(error, (anthropic.RateLimitError, anthropic.APIConnectionError)):
        return True
    return isinstance(error, anthropic.APIStatusError) and error.status_code >= 500


def to_reply(response: anthropic.types.Message, requested_model: str, latency_s: float, retries: int) -> ModelReply:
    usage = {name: int(getattr(response.usage, name, 0) or 0) for name in USAGE_FIELDS}
    if not served_model_ok(requested_model, response.model):
        mismatch = ServedModelMismatch(f"asked for {requested_model}, served by {response.model}")
        raise attach_call(mismatch, response.model, usage)
    text = "".join(block.text for block in response.content if block.type == "text")
    return ModelReply(text, response.model, response.stop_reason or "", usage, latency_s, retries)


async def check_credentials(client: anthropic.AsyncAnthropic) -> None:
    """One free call (list one model) before any paid call, so a missing or refused sign-in stops the run cleanly."""
    await client.models.list(limit=1)


async def try_once(client: anthropic.AsyncAnthropic, request: dict, retries: int) -> ModelReply | Exception:
    """One attempt. A transient error is returned so the caller can retry; any other error is raised."""
    started = time.monotonic()
    try:
        response = await client.messages.create(**request)
    except Exception as error:
        if is_transient(error):
            return error
        raise
    return to_reply(response, request["model"], time.monotonic() - started, retries)


async def create_with_backoff(client: anthropic.AsyncAnthropic, request: dict) -> ModelReply:
    rng = random.Random()
    outcome: ModelReply | Exception = GaveUp("no attempt was made")
    for attempt in range(MAX_ATTEMPTS):
        if attempt:
            await asyncio.sleep(backoff_seconds(attempt - 1, rng))
        outcome = await try_once(client, request, retries=attempt)
        if isinstance(outcome, ModelReply):
            return outcome
    raise GaveUp(f"gave up after {MAX_ATTEMPTS} attempts: {outcome!r}")


async def ask_agent(client: anthropic.AsyncAnthropic, model: str, system_prompt: str, message: str) -> ModelReply:
    """The agent under test: one system prompt, one message from a person, one reply."""
    request = {
        "model": model,
        "max_tokens": AGENT_MAX_TOKENS,
        "system": system_prompt,
        "messages": [{"role": "user", "content": message}],
    }
    return await create_with_backoff(client, request)


async def ask_judge(client: anthropic.AsyncAnthropic, model: str, prompt: str) -> ModelReply:
    """The judge. Structured outputs hold its answer to JUDGE_SCHEMA, so the reply text is valid JSON."""
    request = {
        "model": model,
        "max_tokens": JUDGE_MAX_TOKENS,
        "output_config": {"format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
        "messages": [{"role": "user", "content": prompt}],
    }
    return await create_with_backoff(client, request)
