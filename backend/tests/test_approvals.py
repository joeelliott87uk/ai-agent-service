import asyncio
import uuid

import httpx
import pytest

from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime.approvals import PREVIEW_CHARS, Approvals, preview
from app.runtime.approvals import approvals as shared_approvals
from app.runtime.loop import run_loop
from app.runtime.types import ModelInfo, ModelReply, Tool, ToolCall
from app.tools import file_tools
from main import app

AGENT = uuid.uuid4()


def risky(log):
    return Tool(
        name="danger", description="Does something risky", parameters={"type": "object"},
        function=lambda: log.append("ran") or "done", needs_approval=True,
    )


def safe(log):
    return Tool(
        name="safe", description="Harmless", parameters={"type": "object"},
        function=lambda: log.append("safe ran") or "done",
    )


def calls(*names):
    return ModelReply(tool_calls=[ToolCall(id=str(n), name=name, arguments={}) for n, name in enumerate(names)])


def run(tools, replies, **options):
    provider = FakeProvider(list(replies) + [ModelReply(message="finished")])
    result = asyncio.run(run_loop(provider, [{"role": "user", "content": "go"}], tools, **options))

    return result


def test_an_approved_call_runs():
    log = []

    async def yes(tool, arguments):
        return True

    result = run([risky(log)], [calls("danger")], approve=yes)

    assert log == ["ran"]
    assert result.steps[0]["result"] == "done"


def test_a_declined_call_does_not_run_and_the_agent_is_told():
    log = []

    async def no(tool, arguments):
        return False

    result = run([risky(log)], [calls("danger")], approve=no)

    assert log == []
    assert result.steps[0]["result"] == "Error: the user did not approve this danger call, so it was not run."
    assert result.text == "finished"


def test_a_risky_call_is_refused_when_nobody_can_be_asked():
    log = []

    result = run([risky(log)], [calls("danger")])

    assert log == []
    assert "needs the user's approval" in result.steps[0]["result"]


def test_a_failure_to_ask_counts_as_a_no():
    log = []

    async def broken(tool, arguments):
        raise RuntimeError("no connection")

    result = run([risky(log)], [calls("danger")], approve=broken)

    assert log == []
    assert "could not ask the user" in result.steps[0]["result"]


def test_the_approver_is_told_exactly_what_will_run():
    seen = []
    tool = Tool(
        name="write", description="w", function=lambda path: "ok", needs_approval=True,
        parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    )

    async def spy(name, arguments):
        seen.append((name, arguments))
        return True

    run([tool], [ModelReply(tool_calls=[ToolCall(id="1", name="write", arguments={"path": "a.txt"})])], approve=spy)

    assert seen == [("write", {"path": "a.txt"})]


def test_harmless_tools_never_ask():
    log = []
    asked = []

    async def spy(tool, arguments):
        asked.append(tool)
        return True

    run([safe(log)], [calls("safe")], approve=spy)

    assert log == ["safe ran"]
    assert asked == []


def test_a_call_with_bad_arguments_is_rejected_before_anyone_is_asked():
    asked = []
    tool = Tool(
        name="write", description="w", function=lambda path: "ok", needs_approval=True,
        parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    )

    async def spy(name, arguments):
        asked.append(name)
        return True

    result = run([tool], [ModelReply(tool_calls=[ToolCall(id="1", name="write", arguments={})])], approve=spy)

    assert asked == []
    assert result.steps[0]["result"].startswith("Error: invalid arguments")


def test_time_spent_waiting_for_the_user_does_not_count_against_the_tool():
    log = []

    async def slow_yes(tool, arguments):
        await asyncio.sleep(0.3)
        return True

    result = run([risky(log)], [calls("danger")], approve=slow_yes, tool_timeout=0.1)

    assert log == ["ran"]
    assert result.steps[0]["result"] == "done"


def test_writing_files_needs_approval_and_reading_does_not():
    assert file_tools.write_file_tool().needs_approval
    assert not file_tools.read_file_tool().needs_approval


# The waiting list itself


def test_a_waiting_call_is_listed_and_answered_yes():
    async def scenario():
        book = Approvals()
        waiting = asyncio.create_task(book.ask(AGENT, "write_file", {"path": "a.txt", "overwrite": False}))
        await asyncio.sleep(0)

        listed = book.pending(AGENT)
        assert [(item["tool"], item["arguments"]) for item in listed] == [
            ("write_file", {"path": "a.txt", "overwrite": False})
        ]
        assert book.decide(listed[0]["id"], True)

        return await waiting, book

    answer, book = asyncio.run(scenario())

    assert answer is True
    assert book.pending(AGENT) == []


def test_a_waiting_call_can_be_answered_no():
    async def scenario():
        book = Approvals()
        waiting = asyncio.create_task(book.ask(AGENT, "write_file", {}))
        await asyncio.sleep(0)
        book.decide(book.pending(AGENT)[0]["id"], False)

        return await waiting

    assert asyncio.run(scenario()) is False


def test_no_answer_in_time_means_no_and_the_call_is_removed():
    async def scenario():
        book = Approvals(timeout=0.05)

        return await book.ask(AGENT, "write_file", {}), book

    answer, book = asyncio.run(scenario())

    assert answer is False
    assert book.items == {}


def test_only_the_agents_own_calls_are_listed_and_long_values_are_cut():
    async def scenario():
        book = Approvals()
        mine = asyncio.create_task(book.ask(AGENT, "write_file", {"content": "x" * (PREVIEW_CHARS + 50)}))
        other = asyncio.create_task(book.ask(uuid.uuid4(), "write_file", {}))
        await asyncio.sleep(0)

        listed = book.pending(AGENT)
        for item in list(book.items.values()):
            item.answer.set_result(False)
        await asyncio.gather(mine, other)

        return listed

    listed = asyncio.run(scenario())

    assert len(listed) == 1
    assert listed[0]["arguments"]["content"].endswith("… (50 more characters)")


def test_an_unknown_or_already_answered_approval_cannot_be_decided():
    async def scenario():
        book = Approvals()
        waiting = asyncio.create_task(book.ask(AGENT, "write_file", {}))
        await asyncio.sleep(0)
        approval_id = book.pending(AGENT)[0]["id"]

        first = book.decide(approval_id, True)
        second = book.decide(approval_id, False)
        await waiting

        return first, second, book.decide("nope", True)

    assert asyncio.run(scenario()) == (True, False, False)


# The whole thing through the chat endpoint


@pytest.fixture
def writing_agent(session, monkeypatch, tmp_path):
    fake = FakeProvider(
        [
            ModelReply(tool_calls=[ToolCall(
                id="1", name="write_file",
                arguments={"path": "plan.txt", "content": "step one", "overwrite": False},
            )]),
            ModelReply(message="All done"),
        ],
        models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")],
    )
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    monkeypatch.setattr(file_tools, "WORKSPACE", tmp_path)
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session
    agent = Agent(
        name="Atlas", description="", gender="female", model_id="fake-chat",
        voice_id=None, headshot="", system_prompt="Be precise.",
    )
    session.add(agent)
    session.commit()

    yield agent, tmp_path

    app.dependency_overrides.clear()
    registry.clear_cache()
    shared_approvals.items.clear()


async def chat_and_answer(agent, approved):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        chatting = asyncio.create_task(client.post("/chat", json={"message": "write it", "agent_id": str(agent.id)}))

        for _ in range(100):
            listed = (await client.get(f"/agents/{agent.id}/approvals")).json()
            if listed:
                break
            await asyncio.sleep(0.01)

        assert not chatting.done()
        answered = await client.post(f"/approvals/{listed[0]['id']}", json={"approved": approved})
        reply = await chatting

        return listed, answered, reply


def test_the_chat_waits_for_a_yes_and_then_writes_the_file(writing_agent):
    agent, workspace = writing_agent

    listed, answered, reply = asyncio.run(chat_and_answer(agent, True))

    assert listed[0]["tool"] == "write_file"
    assert listed[0]["arguments"] == {"path": "plan.txt", "content": "step one", "overwrite": False}
    assert answered.status_code == 204
    assert reply.json()["response"] == "All done"
    assert (workspace / "agents" / str(agent.id) / "plan.txt").read_text() == "step one"


def test_the_chat_carries_on_without_writing_after_a_no(writing_agent):
    agent, workspace = writing_agent

    listed, answered, reply = asyncio.run(chat_and_answer(agent, False))

    assert reply.status_code == 200
    assert not (workspace / "agents" / str(agent.id) / "plan.txt").exists()
    assert "did not approve" in reply.json()["steps"][0]["result"]


def test_answering_an_unknown_approval_is_a_404():
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.post("/approvals/nope", json={"approved": True})

    assert asyncio.run(scenario()).status_code == 404


def test_a_list_of_files_is_shown_as_readable_text():
    text = preview([{"path": "a.md", "content": "one"}, {"path": "b/c.md", "content": "two"}])

    assert text.startswith("a.md\n")
    assert "one" in text and "b/c.md" in text and "two" in text
    assert "{" not in text