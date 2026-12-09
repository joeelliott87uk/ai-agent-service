from app.providers.openai_provider import OpenAIProvider, parse_arguments, to_openai_input, to_openai_tools
from app.runtime.types import Tool


def test_tools_are_sent_as_strict_functions_and_nothing_else():
    tool = Tool(name="add", description="Add", parameters={"type": "object"}, function=lambda: 0)

    converted = to_openai_tools([tool])

    assert converted == [{
        "type": "function",
        "name": "add",
        "strict": True,
        "description": "Add",
        "parameters": {"type": "object"},
    }]


def test_the_provider_declares_that_it_can_generate_images():
    assert "image_generation" in OpenAIProvider.capabilities


def test_valid_arguments_are_parsed():
    assert parse_arguments('{"path": "notes.txt"}') == {"path": "notes.txt"}


def test_malformed_arguments_are_passed_on_as_text_for_the_loop_to_reject():
    assert parse_arguments('{"path": "notes.t') == '{"path": "notes.t'


def test_input_replays_raw_and_converts_tool_results():
    raw_item = {"type": "function_call", "call_id": "c1", "name": "add", "arguments": "{}"}
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None, "raw": [raw_item]},
        {"role": "tool", "tool_call_id": "c1", "content": "3"},
    ]

    items = to_openai_input(messages)

    assert items[0] == {"role": "user", "content": "hi"}
    assert items[1] == raw_item
    assert items[2] == {"type": "function_call_output", "call_id": "c1", "output": "3"}


def test_plain_text_history_becomes_an_assistant_message():
    messages = [{"role": "assistant", "content": "earlier answer"}]

    assert to_openai_input(messages) == [{"role": "assistant", "content": "earlier answer"}]
