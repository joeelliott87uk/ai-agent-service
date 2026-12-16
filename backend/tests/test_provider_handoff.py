"""A saved run may be resumed after switching an agent to another provider. Each provider stores its own reply items
in `raw`, so every provider must only replay `raw` items in its own shape and rebuild assistant text and tool calls
from the portable fields whenever `raw` came from somewhere else."""
import json
from types import SimpleNamespace

import pytest
from google.genai._gaos.models.createinteraction import CreateInteractionRequest

from app.providers.anthropic_provider import to_claude_messages
from app.providers.google_genai_provider import to_gemini_input
from app.providers.openai_provider import to_openai_input
from app.providers.sogni_provider import to_messages as to_sogni_messages
from app.runtime.types import ToolCall

CALL = ToolCall(id="call_1", name="read_file", arguments={"path": "notes.txt"})

RAW_BY_PROVIDER = {
    "google": [
        {"type": "thought", "signature": "YWJj", "summary": [{"type": "text", "text": "checking"}]},
        {"type": "model_output", "content": [{"type": "text", "text": "Checking notes."}]},
        {"type": "function_call", "id": CALL.id, "name": CALL.name, "arguments": CALL.arguments},
    ],
    "anthropic": [
        {"type": "thinking", "thinking": "checking", "signature": "sig_1"},
        {"type": "text", "text": "Checking notes."},
        {"type": "tool_use", "id": CALL.id, "name": CALL.name, "input": CALL.arguments},
    ],
    "openai": [
        {"type": "reasoning", "id": "rs_1", "summary": []},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Checking notes."}]},
        {"type": "function_call", "id": "fc_1", "call_id": CALL.id, "name": CALL.name, "arguments": json.dumps(CALL.arguments)},
    ],
    "sogni": [
        {
            "role": "assistant",
            "content": "Checking notes.",
            "reasoning_content": "checking",
            "tool_calls": [{"id": CALL.id, "type": "function", "function": {"name": CALL.name, "arguments": json.dumps(CALL.arguments)}}],
        },
    ],
}


def conversation(source):
    return [
        {"role": "user", "content": "read my notes"},
        {"role": "assistant", "content": "Checking notes.", "tool_calls": [CALL], "raw": RAW_BY_PROVIDER[source]},
        {"role": "tool", "tool_call_id": CALL.id, "content": "[This older output was removed to save space. Use recall_output with step 391 if you need it.]"},
        {"role": "user", "content": "carry on"},
    ]


@pytest.mark.parametrize("source", list(RAW_BY_PROVIDER))
def test_gemini_validates_history_from_every_provider(source):
    steps = to_gemini_input(conversation(source))

    # Prove against google-genai's real request validator that no foreign raw item trips decline_sibling_variants.
    CreateInteractionRequest.model_validate({"body": {"model": "gemini-3.5-flash", "input": steps, "store": False}})

    calls = [step for step in steps if step.get("type") == "function_call"]
    outputs = [step for step in steps if step.get("type") == "model_output"]
    results = [step for step in steps if step.get("type") == "function_result"]

    assert calls == [{"type": "function_call", "id": CALL.id, "name": CALL.name, "arguments": CALL.arguments}]
    assert outputs == [{"type": "model_output", "content": [{"type": "text", "text": "Checking notes."}]}]
    assert len(results) == 1 and results[0]["call_id"] == CALL.id and results[0]["name"] == CALL.name

    if source == "google":
        assert any(step.get("type") == "thought" for step in steps)
    else:
        assert not any(step.get("type") in {"thought", "thinking", "text", "tool_use", "reasoning", "message"} for step in steps)


@pytest.mark.parametrize("source", list(RAW_BY_PROVIDER))
def test_openai_replays_own_raw_and_rebuilds_foreign_raw(source):
    items = to_openai_input(conversation(source))

    calls = [item for item in items if isinstance(item, dict) and item.get("type") == "function_call"]
    assert len(calls) == 1
    assert calls[0]["call_id"] == CALL.id
    assert calls[0]["name"] == CALL.name
    assert json.loads(calls[0]["arguments"]) == CALL.arguments

    if source == "openai":
        assert any(item.get("type") == "reasoning" for item in items)
    else:
        assert not any(item.get("type") in {"thought", "model_output", "thinking", "text", "tool_use"} for item in items)
        assert {"role": "assistant", "content": "Checking notes."} in items


def test_openai_replays_live_sdk_objects_and_claude_ignores_them():
    sdk_item = SimpleNamespace(type="function_call", call_id=CALL.id, name=CALL.name, arguments=json.dumps(CALL.arguments))
    messages = [
        {"role": "user", "content": "read my notes"},
        {"role": "assistant", "content": "Checking notes.", "tool_calls": [CALL], "raw": [sdk_item]},
        {"role": "tool", "tool_call_id": CALL.id, "content": "hello"},
    ]

    assert to_openai_input(messages)[1] is sdk_item

    turns = to_claude_messages(messages)
    assistant_blocks = turns[1]["content"]
    assert {"type": "text", "text": "Checking notes."} in assistant_blocks
    assert {"type": "tool_use", "id": CALL.id, "name": CALL.name, "input": CALL.arguments} in assistant_blocks


@pytest.mark.parametrize("source", list(RAW_BY_PROVIDER))
def test_claude_replays_own_raw_and_rebuilds_foreign_raw(source):
    turns = to_claude_messages(conversation(source))

    assistant_blocks = turns[1]["content"]
    assert any(b.get("type") == "text" and b.get("text") == "Checking notes." for b in assistant_blocks)
    assert any(b.get("type") == "tool_use" and b.get("id") == CALL.id and b.get("input") == CALL.arguments for b in assistant_blocks)

    if source == "anthropic":
        assert any(b.get("type") == "thinking" and b.get("signature") == "sig_1" for b in assistant_blocks)
    else:
        assert not any(b.get("type") in {"thought", "model_output", "function_call", "reasoning", "message"} for b in assistant_blocks)


@pytest.mark.parametrize("source", list(RAW_BY_PROVIDER))
def test_sogni_replays_own_raw_and_rebuilds_foreign_raw(source):
    items = to_sogni_messages(conversation(source))

    assistants = [item for item in items if item.get("role") == "assistant"]
    assert len(assistants) == 1
    assert "type" not in assistants[0]
    assert assistants[0]["content"] == "Checking notes."
    assert assistants[0]["tool_calls"][0]["id"] == CALL.id
    assert json.loads(assistants[0]["tool_calls"][0]["function"]["arguments"]) == CALL.arguments

    if source == "sogni":
        assert assistants[0]["reasoning_content"] == "checking"
    else:
        assert "reasoning_content" not in assistants[0]


def test_gemini_and_openai_rebuild_tool_calls_when_raw_is_missing():
    messages = [
        {"role": "user", "content": "read my notes"},
        {"role": "assistant", "content": None, "tool_calls": [CALL]},
        {"role": "tool", "tool_call_id": CALL.id, "content": "hello"},
    ]

    gemini_steps = to_gemini_input(messages)
    CreateInteractionRequest.model_validate({"body": {"model": "gemini-3.5-flash", "input": gemini_steps, "store": False}})
    assert gemini_steps[1] == {"type": "function_call", "id": CALL.id, "name": CALL.name, "arguments": CALL.arguments}

    openai_items = to_openai_input(messages)
    assert openai_items[1] == {"type": "function_call", "call_id": CALL.id, "name": CALL.name, "arguments": json.dumps(CALL.arguments)}
