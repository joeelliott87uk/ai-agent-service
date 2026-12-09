import asyncio
import time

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


def run(provider, max_steps=8, tools=None, **limits):
    messages = [{"role": "user", "content": "hello"}]
    return asyncio.run(run_loop(provider, messages, tools or [add_tool], max_steps=max_steps, **limits))


def make_tool(name, function):
    return Tool(
        name=name,
        description="A test tool.",
        parameters={"type": "object", "properties": {}, "required": []},
        function=function,
    )


def test_direct_answer():
    provider = FakeProvider([ModelReply(message="Hi there")])

    result = run(provider)

    assert result.text == "Hi there"
    assert result.steps == []
    assert not result.stopped_early
    assert result.stop_reason is None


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
    assert result.stop_reason == "step_limit"
    assert len(result.steps) == 3
    assert len(provider.calls) == 3


def test_a_failing_tool_is_reported_to_the_model_and_the_loop_continues():
    def explode():
        raise ValueError("disk on fire")

    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="explode", arguments={})]),
        ModelReply(message="That tool failed, sorry"),
    ])

    result = run(provider, tools=[make_tool("explode", explode)])

    assert result.text == "That tool failed, sorry"
    assert result.steps[0]["result"] == "Error: disk on fire"
    assert provider.calls[-1][-1] == {"role": "tool", "tool_call_id": "1", "content": "Error: disk on fire"}


def test_an_unknown_tool_is_reported_to_the_model_and_the_loop_continues():
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="missing", arguments={})]),
        ModelReply(message="I could not do that"),
    ])

    result = run(provider)

    assert result.text == "I could not do that"
    assert result.steps[0]["result"] == "Error: unknown tool missing"


def test_a_slow_tool_does_not_block_the_event_loop():
    def slow():
        time.sleep(0.2)
        return "done"

    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="slow", arguments={})]),
        ModelReply(message="finished"),
    ])
    ticks = []

    async def ticker():
        while True:
            await asyncio.sleep(0.01)
            ticks.append(1)

    async def main():
        background = asyncio.create_task(ticker())
        messages = [{"role": "user", "content": "go"}]
        result = await run_loop(provider, messages, [make_tool("slow", slow)])
        background.cancel()
        return result

    result = asyncio.run(main())

    assert result.text == "finished"
    assert result.steps[0]["result"] == "done"
    # While the tool slept for 0.2s, other work kept running
    assert len(ticks) >= 5


class HangingProvider:
    async def complete(self, messages, tools, system=None):
        await asyncio.sleep(10)

    async def list_models(self):
        return []


def test_a_hung_model_call_stops_the_run_with_a_readable_message():
    started = time.monotonic()

    result = run(HangingProvider(), model_timeout=0.05)

    assert time.monotonic() - started < 2
    assert result.stopped_early
    assert result.stop_reason == "model_timeout"
    assert "did not respond within 0.05 seconds" in result.text


def test_a_hung_tool_is_reported_to_the_model_and_the_loop_continues():
    def hang():
        time.sleep(0.3)
        return "too late"

    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="hang", arguments={})]),
        ModelReply(message="The tool timed out, so I could not finish"),
    ])

    result = run(provider, tools=[make_tool("hang", hang)], tool_timeout=0.05)

    assert result.text == "The tool timed out, so I could not finish"
    assert result.steps[0]["result"] == "Error: tool hang timed out after 0.05 seconds"
    assert not result.stopped_early

def test_the_trace_records_how_long_each_model_call_and_tool_took():
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="add", arguments={"a": 2, "b": 3})]),
        ModelReply(message="The answer is 5"),
    ])

    result = run(provider)

    assert [(entry["kind"], entry.get("name")) for entry in result.trace] == [
        ("model", None),
        ("tool", "add"),
        ("model", None),
    ]
    assert all(entry["ok"] and entry["seconds"] >= 0 for entry in result.trace)


def test_the_trace_marks_a_failed_tool_call():
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="missing", arguments={})]),
        ModelReply(message="I could not do that"),
    ])

    result = run(provider)

    assert [entry["ok"] for entry in result.trace] == [True, False, True]