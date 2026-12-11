"""The coach through the agy CLI (Google Antigravity), for Gemini models.

agy is an agent harness, not a bare model API. It adds its own instructions (about 10,700
input tokens on an empty prompt), and the coach's prompt goes into the user message instead of
the system prompt, so these runs are not like for like with the API runs. agy draws on the
account's Gemini quota instead of billing per call, and it does not report which model answered.
"""
import asyncio
import json
import tempfile
import time

from suite.harness import ModelReply

AGY_PREFIX = "agy:"
AGY_SHARE_OF_CASE_TIME = 0.6   # the rest of the case's time limit is left for the judge

AGY_PROMPT = """<instructions>
{system_prompt}
</instructions>

You are the conversation coach these instructions describe. Reply to the message below as that coach. Output only the reply to the person: no preamble, no notes, and no tools.

<message>
{message}
</message>"""


class AgyFailure(Exception):
    """agy exited with an error, or its output did not report a successful turn."""


def is_agy(model: str) -> bool:
    return model.startswith(AGY_PREFIX)


def agy_command(model_name: str, prompt: str, timeout_s: int) -> list[str]:
    """Print mode, JSON out, sandboxed terminal, no slash commands. Never skips permission prompts."""
    return [
        "agy", "--print", prompt, "--model", model_name, "--output-format", "json",
        "--sandbox", "--disable-slash-commands", "--print-timeout", f"{timeout_s}s",
    ]


def usage_from(usage: dict) -> dict[str, int]:
    """agy reports thinking separately; it is counted with the output, as the API counts it."""
    return {
        "input_tokens": int(usage.get("input_tokens", 0)),
        "output_tokens": int(usage.get("output_tokens", 0)) + int(usage.get("thinking_tokens", 0)),
        "cache_read_input_tokens": int(usage.get("cache_read_tokens", 0)),
        "cache_creation_input_tokens": 0,
    }


def reply_from(output: bytes, requested_model: str, latency_s: float) -> ModelReply:
    try:
        data = json.loads(output)
    except ValueError as error:
        raise AgyFailure(f"agy printed something other than JSON: {output[:200]!r}") from error
    if not isinstance(data, dict) or data.get("status") != "SUCCESS":
        raise AgyFailure(f"agy did not report success: {str(data)[:200]}")
    text = str(data.get("response", "")).strip()
    return ModelReply(text, requested_model, "end_turn", usage_from(data.get("usage", {})), latency_s, 0)


async def run_in_empty_folder(command: list[str]) -> tuple[int, bytes, bytes]:
    """Runs agy in a new empty folder, so the agent has no files to read. Killed if the case times out."""
    with tempfile.TemporaryDirectory(prefix="coach-eval-agy-") as workdir:
        process = await asyncio.create_subprocess_exec(
            *command, cwd=workdir, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await process.communicate()
        except asyncio.CancelledError:
            process.kill()
            raise
    return process.returncode, out, err


async def ask_agent_agy(model: str, system_prompt: str, message: str, case_timeout_s: float) -> ModelReply:
    prompt = AGY_PROMPT.format(system_prompt=system_prompt, message=message)
    command = agy_command(model.removeprefix(AGY_PREFIX), prompt, int(case_timeout_s * AGY_SHARE_OF_CASE_TIME))
    started = time.monotonic()
    code, out, err = await run_in_empty_folder(command)
    if code != 0:
        raise AgyFailure(f"agy exited with {code}: {err.decode(errors='replace')[:300]}")
    return reply_from(out, model, time.monotonic() - started)
