import asyncio

from app.providers.fake_provider import FakeProvider
from app.runtime.loop import run_loop
from app.runtime.permissions import Permissions
from app.runtime.types import ModelReply, Tool, ToolCall


def make_tool(name, function):
    return Tool(
        name=name,
        description="A test tool.",
        parameters={"type": "object", "properties": {}, "required": []},
        function=function,
    )


def run(provider, tools, permissions=None):
    messages = [{"role": "user", "content": "hello"}]
    return asyncio.run(run_loop(provider, messages, tools, permissions=permissions))


def test_everything_is_allowed_by_default():
    permissions = Permissions()

    assert permissions.check("anything") is None
    assert [tool.name for tool in permissions.filter([make_tool("a", len)])] == ["a"]


def test_only_the_allowed_tools_are_offered_to_the_model():
    provider = FakeProvider([ModelReply(message="hi")])
    tools = [make_tool("read", lambda: "x"), make_tool("write", lambda: "x")]

    run(provider, tools, Permissions(frozenset({"read"})))

    assert provider.tool_names == [["read"]]


def test_an_agent_with_no_allowed_tools_is_offered_none():
    provider = FakeProvider([ModelReply(message="hi")])

    run(provider, [make_tool("read", lambda: "x")], Permissions(frozenset()))

    assert provider.tool_names == [[]]


def test_a_call_to_a_tool_that_is_not_allowed_is_denied_and_never_runs():
    calls = []

    def write():
        calls.append("write")
        return "written"

    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="write", arguments={})]),
        ModelReply(message="I could not write"),
    ])
    tools = [make_tool("read", lambda: "x"), make_tool("write", write)]

    result = run(provider, tools, Permissions(frozenset({"read"})))

    assert calls == []
    assert result.steps[0]["result"] == "Error: permission denied: the write tool is not enabled for this agent"
    assert [entry["ok"] for entry in result.trace] == [True, False, True]
    assert result.text == "I could not write"


def test_permissions_are_checked_before_the_arguments_are():
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="write", arguments="not even an object")]),
        ModelReply(message="done"),
    ])

    result = run(provider, [make_tool("write", lambda: "x")], Permissions(frozenset()))

    assert result.steps[0]["result"].startswith("Error: permission denied")


def test_an_allowed_tool_still_runs():
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="read", arguments={})]),
        ModelReply(message="done"),
    ])

    result = run(provider, [make_tool("read", lambda: "contents")], Permissions(frozenset({"read"})))

    assert result.steps[0]["result"] == "contents"
