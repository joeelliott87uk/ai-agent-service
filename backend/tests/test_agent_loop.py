import asyncio

from app.providers.fake_provider import FakeProvider
from app.runtime.loop import run_loop
from app.runtime.types import ModelReply, Tool, ToolCall


def add(a, b):
    return a + b


add_tool = Tool(
    name="add",
    description="Add two numbers.",
    parameters={
        "type": "object",
        "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
        "required": ["a", "b"],
    },
    function=add,
)


def run(provider, max_steps=8):
    messages = [{"role": "user", "content": "hello"}]
    return asyncio.run(run_loop(provider, messages, [add_tool], max_steps=max_steps))


def test_direct_answer():
    provider = FakeProvider([ModelReply(message="Hi there")])

    result = run(provider)

    assert result.text == "Hi there"
    assert result.steps == []
    assert not result.stopped_early


def test_tool_call_then_answer():
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="add", arguments={"a": 2, "b": 3})]),
        ModelReply(message="The answer is 5"),
    ])

    result = run(provider)

    assert result.text == "The answer is 5"
    assert result.steps == [{"tool": "add", "arguments": {"a": 2, "b": 3}, "result": "5"}]
    assert provider.calls[-1][-1] == {"role": "tool", "tool_call_id": "1", "content": "5"}


def test_step_limit():
    looping = ModelReply(tool_calls=[ToolCall(id="1", name="add", arguments={"a": 1, "b": 1})])
    provider = FakeProvider([looping] * 20)

    result = run(provider, max_steps=3)

    assert result.stopped_early
    assert len(result.steps) == 3
    assert len(provider.calls) == 3