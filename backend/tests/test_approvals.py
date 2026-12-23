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
    assert listed[0]["worker"] == agent.name and listed[0]["can_remember"] is True  # the card names who is asking


def test_what_a_chat_asked_and_was_told_is_on_record(writing_agent, session):
    agent, workspace = writing_agent
    asyncio.run(chat_and_answer(agent, True))
    kept = session.query(Approval).one()

    assert (kept.status, kept.tool, kept.worker, kept.agent_id) == ("approved", "write_file", agent.name, agent.id) and kept.run_id is not None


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

# --- approvals that last a long build ---

from app.persistence.models import Approval  # noqa: E402
from app.runtime.approvals import APPROVAL_TIMEOUT_SECONDS, asked_by, can_remember, lapse_waiting  # noqa: E402

RUN = uuid.uuid4()


async def answered(box, tool, arguments, approved=True, remember=False, **asking):
    """Asks, and answers the card as the user would once it is showing."""
    waiting = asyncio.ensure_future(box.ask(AGENT, tool, arguments, **asking))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    cards = box.pending(AGENT)

    if cards:
        box.decide(cards[0]["id"], approved, remember)

    return await waiting, cards


def test_a_question_waits_for_as_long_as_it_takes_unless_a_limit_is_set():
    async def scenario():
        box = Approvals()
        waiting = asyncio.ensure_future(box.ask(AGENT, "run_command", {"command": "npm test", "network": False}))
        await asyncio.sleep(0.05)

        assert not waiting.done() and box.pending(AGENT)[0]["waiting_seconds"] == 0

        box.decide(box.pending(AGENT)[0]["id"], True)

        return await waiting

    assert APPROVAL_TIMEOUT_SECONDS == 0 and asyncio.run(scenario()) is True


def test_every_question_and_its_answer_is_kept(session):
    engine = session.get_bind()

    async def scenario():
        box = Approvals()
        waiting = asyncio.ensure_future(box.ask(AGENT, "run_command", {"command": "npm test", "network": False}, run_id=RUN, worker="Atlas's tester", engine=engine))
        await asyncio.sleep(0.01)
        before = [(row.status, row.worker, row.tool, row.covers, row.arguments) for row in session.query(Approval).all()]
        box.decide(box.pending(AGENT)[0]["id"], False)
        await waiting

        return before

    assert asyncio.run(scenario()) == [("waiting", "Atlas's tester", "run_command", "run_command:off", {"command": "npm test", "network": False})]
    session.expire_all()
    kept = session.query(Approval).one()

    assert (kept.status, kept.remember, kept.run_id) == ("denied", False, RUN) and kept.decided_at is not None


def test_a_kind_of_action_allowed_for_the_job_is_still_allowed_after_a_restart(session):
    engine = session.get_bind()
    asking = {"run_id": RUN, "worker": "Atlas", "engine": engine}

    async def scenario():
        first = Approvals()
        said, cards = await answered(first, "write_file", {"path": "a.txt", "content": "x"}, remember=True, **asking)

        assert said is True and cards[0]["can_remember"] is True
        assert await first.ask(AGENT, "write_file", {"path": "b.txt", "content": "y"}, **asking) is True  # not asked again in the same job

        restarted = Approvals()  # a new server process, with nothing in memory

        assert await restarted.ask(AGENT, "write_file", {"path": "c.txt", "content": "z"}, **asking) is True
        assert restarted.pending(AGENT) == []

        _, other = await answered(restarted, "write_file", {"path": "d.txt", "content": "z"}, run_id=uuid.uuid4(), worker="Atlas", engine=engine)

        return other

    assert len(asyncio.run(scenario())) == 1  # another job has to ask for itself


def test_decisions_are_always_asked_whatever_was_said_before(session):
    engine = session.get_bind()
    asking = {"run_id": RUN, "worker": "Atlas", "engine": engine}

    async def scenario():
        box = Approvals()
        seen = []

        for tool in ("open_pull_request", "keep_spending", "complete_phase", "propose_images", "propose_workflow"):
            _, cards = await answered(box, tool, {"what": 1}, remember=True, **asking)
            _, again = await answered(box, tool, {"what": 2}, **asking)
            seen.append((cards[0]["can_remember"], len(again)))

        return seen

    assert asyncio.run(scenario()) == [(False, 1)] * 5 and not can_remember("open_pull_request") and can_remember("start_server")
    assert [row.remember for row in session.query(Approval).all()] == [False] * 10


def test_cards_are_listed_oldest_first_with_the_name_of_who_is_asking():
    async def scenario():
        box = Approvals()
        asks = [asyncio.ensure_future(box.ask(AGENT, "run_command", {"command": name, "network": False}, worker=worker)) for name, worker in (("one", "Atlas"), ("two", "Atlas's tester"), ("three", "The builder of api"))]
        await asyncio.sleep(0.01)
        listed = [(card["worker"], card["arguments"]["command"]) for card in box.pending(AGENT)]
        box.deny_agent(AGENT)
        await asyncio.gather(*asks)

        return listed

    assert asyncio.run(scenario()) == [("Atlas", "one"), ("Atlas's tester", "two"), ("The builder of api", "three")]


def test_a_helpers_question_is_asked_in_its_own_name():
    calls = []

    async def approve(tool, arguments, worker=None):
        calls.append((tool, worker))

        return True

    async def plain(tool, arguments):
        calls.append((tool, "nobody named"))

        return True

    async def scenario():
        await asked_by(approve, "Atlas's tester")("run_command", {})
        await asked_by(asked_by(approve, "Atlas's tester"), "outer")("run_command", {})
        await asked_by(plain, "Atlas's tester")("run_command", {})

    asyncio.run(scenario())

    assert calls == [("run_command", "Atlas's tester"), ("run_command", "outer"), ("run_command", "nobody named")] and asked_by(None, "x") is None


def test_a_question_cut_off_by_a_restart_is_closed(session):
    session.add_all([
        Approval(id="a", agent_id=AGENT, run_id=RUN, tool="run_command", covers="run_command:off", arguments={}, status="waiting"),
        Approval(id="b", agent_id=AGENT, run_id=RUN, tool="run_command", covers="run_command:off", arguments={}, status="approved"),
    ])
    session.commit()

    assert lapse_waiting(session) == 1 and sorted(row.status for row in session.query(Approval).all()) == ["approved", "lapsed"]


def test_what_is_allowed_in_a_chat_is_not_asked_again_with_the_next_message(writing_agent, session):
    agent, workspace = writing_agent

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = asyncio.create_task(client.post("/chat", json={"message": "write it", "agent_id": str(agent.id)}))

            for _ in range(100):
                listed = (await client.get(f"/agents/{agent.id}/approvals")).json()
                if listed:
                    break
                await asyncio.sleep(0.01)

            await client.post(f"/approvals/{listed[0]['id']}", json={"approved": True, "remember": True})
            chat = (await first).json()["conversation_id"]
            again = await asyncio.wait_for(client.post("/chat", json={"message": "write another", "agent_id": str(agent.id), "conversation_id": chat}), 5)
            elsewhere = asyncio.create_task(client.post("/chat", json={"message": "write it", "agent_id": str(agent.id)}))

            for _ in range(100):
                asked = (await client.get(f"/agents/{agent.id}/approvals")).json()
                if asked:
                    break
                await asyncio.sleep(0.01)

            await client.post(f"/approvals/{asked[0]['id']}", json={"approved": False})
            await elsewhere

            return chat, again.json(), asked

    def write(name, text):
        return [ModelReply(tool_calls=[ToolCall(id=name, name="write_file", arguments={"path": name, "content": text, "overwrite": False})]), ModelReply(message="All done")]

    registry.PROVIDERS["fake"]().replies = [*write("plan.txt", "step one"), *write("second.txt", "step two"), *write("third.txt", "step three")]
    chat, again, asked = asyncio.run(scenario())

    assert again["response"] == "All done" and (workspace / "agents" / str(agent.id) / "second.txt").read_text() == "step two"  # written with no card
    assert len(asked) == 1  # a different chat still has to ask for itself
    assert [row.run_id for row in session.query(Approval).filter_by(remember=True).all()] == [uuid.UUID(chat)]  # kept under the chat, so it holds after a restart too
