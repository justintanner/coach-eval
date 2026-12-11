"""Reading agy's JSON output and building its command. No agy calls."""
import json

import pytest

from suite.agy_calls import AgyFailure, agy_command, is_agy, reply_from
from suite.runner import failure_class

# The shape agy 1.5.29 printed for a real one-word reply on 11 Dec 2026.
REAL_SHAPE = {
    "conversation_id": "8437d16f-eb39-4e3f-b8be-be02d7e857c8", "status": "SUCCESS", "response": "ready\n",
    "duration_seconds": 4.797473, "num_turns": 1,
    "usage": {"input_tokens": 10678, "output_tokens": 23, "thinking_tokens": 21, "cache_read_tokens": 0, "total_tokens": 10701},
}


def test_a_successful_turn_becomes_a_reply_with_thinking_counted_as_output():
    reply = reply_from(json.dumps(REAL_SHAPE).encode(), "agy:gemini-4-neon-xhigh", 5.0)
    assert (reply.text, reply.model, reply.stop_reason) == ("ready", "agy:gemini-4-neon-xhigh", "end_turn")
    assert reply.usage == {"input_tokens": 10678, "output_tokens": 44, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}


@pytest.mark.parametrize("output", [b"not json", json.dumps({"status": "ERROR"}).encode(), b"[]"])
def test_anything_but_a_successful_turn_is_a_failed_attempt_not_a_wrong_answer(output: bytes):
    with pytest.raises(AgyFailure) as caught:
        reply_from(output, "agy:gemini-4-neon-xhigh", 1.0)
    assert failure_class(caught.value) == "api_error"


def test_the_command_is_sandboxed_and_never_skips_permission_prompts():
    command = agy_command("gemini-4-neon-xhigh", "a prompt", 180)
    assert command[:3] == ["agy", "--print", "a prompt"]
    assert "--sandbox" in command and "--dangerously-skip-permissions" not in command
    assert command[command.index("--print-timeout") + 1] == "180s"


def test_only_models_named_with_the_agy_prefix_go_to_agy():
    assert is_agy("agy:gemini-4-neon-xhigh")
    assert not is_agy("claude-opus-5-5")
