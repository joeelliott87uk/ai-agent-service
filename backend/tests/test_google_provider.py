from app.providers.google_genai_provider import classify, to_gemini_input
from app.runtime.types import ToolCall


def test_classify_uses_actions_and_names():
    assert classify("gemini-3.5-flash", ["generateContent"]) == "chat"
    assert classify("gemini-3-pro-image", ["generateContent"]) == "image"
    assert classify("gemini-nano-banana-3", ["generateContent"]) == "image"
    assert classify("gemini-embedding-001", ["embedContent"]) == "embedding"
    assert classify("deep-research-max-preview-04-2026", ["generateContent"]) == "other"
    assert classify("gemma-4-31b-it", ["generateContent"]) == "other"


def test_tool_results_carry_the_tool_name():
    call = ToolCall(id="c1", name="read_file", arguments={"path": "notes.txt"})
    messages = [
        {"role": "user", "content": "read my notes"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [call],
            "raw": [{"type": "function_call", "id": "c1", "name": "read_file", "arguments": {"path": "notes.txt"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "hello"},
    ]

    steps = to_gemini_input(messages)

    assert steps[0]["type"] == "user_input"
    assert steps[-1] == {
        "type": "function_result",
        "name": "read_file",
        "call_id": "c1",
        "result": [{"type": "text", "text": "hello"}],
    }