import asyncio
import uuid

from fastapi.testclient import TestClient

from app.runtime.approvals import Approvals, Declined, edited
from app.runtime.types import ModelReply, ToolCall
from app.runtime.workflows import PROPOSE_TOOL
from main import app
from tests.test_workflows import done, propose, provider, save_agent, say  # noqa: F401  (provider is a fixture)

AGENT = uuid.uuid4()
PHASES = [
    {"name": "Plan", "instructions": "Write the plan.", "gate": "none", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
    {"name": "Build", "instructions": "Build the page.", "gate": "approval", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
    {"name": "Polish", "instructions": "Tidy it.", "gate": "none", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
]


def write(call_id, path):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name="write_file", arguments={"path": path, "content": f"{path}\n", "overwrite": False})])


def results(provider, turn):
    return [message["content"] for message in provider.calls[turn] if message["role"] == "tool"]


def builder(session, autonomous=True):
    agent = save_agent(session)
    agent.autonomous, agent.tools = autonomous, ["read_file", "write_file"]
    session.commit()

    return agent


def answers(monkeypatch, answer):
    """Stands in for the user at the approval card: answer(tool, arguments) is what they say."""
    from app.api import chat as chat_api

    asked = []

    async def ask(agent_id, tool, arguments, **asking):
        asked.append(tool)

        return answer(tool, arguments)

    monkeypatch.setattr(chat_api.approvals, "ask", ask)

    return asked


# Plan first.

def test_with_plan_first_nothing_is_changed_until_a_workflow_is_approved(provider, session, monkeypatch):
    asked = answers(monkeypatch, lambda tool, arguments: True)
    agent = builder(session)
    provider.replies = [write("w1", "early.txt"), propose(phases=PHASES[:1]), write("w2", "PLAN.md"), done("Plan", "d"), say("Planned.")]

    TestClient(app).post("/chat", json={"message": "Build the site.", "agent_id": str(agent.id), "plan_first": True})

    assert "propose_workflow" in provider.systems[0] and "plan before anything is changed" in provider.systems[0]
    assert results(provider, 1)[-1].startswith("Error: this job needs a plan first")  # the change it tried before any plan
    assert results(provider, 3)[-1].startswith("Wrote") or "PLAN.md" in results(provider, 3)[-1]  # after the plan was approved, the same kind of step goes through
    assert asked[0] == PROPOSE_TOOL


def test_without_plan_first_an_agent_changes_files_as_before(provider, session, monkeypatch):
    answers(monkeypatch, lambda tool, arguments: True)
    agent = builder(session)
    provider.replies = [write("w1", "early.txt"), say("Done.")]

    TestClient(app).post("/chat", json={"message": "Add a file.", "agent_id": str(agent.id)})

    assert not results(provider, 1)[-1].startswith("Error")


def test_plan_first_gives_an_agent_that_asks_before_each_step_the_way_to_propose_too(provider, session, monkeypatch):
    answers(monkeypatch, lambda tool, arguments: True)
    agent = builder(session, autonomous=False)
    provider.replies = [say("I will plan.")]

    TestClient(app).post("/chat", json={"message": "Build the site.", "agent_id": str(agent.id), "plan_first": True})

    assert PROPOSE_TOOL in provider.tool_names[0]


# A no with a reason.

def test_a_plan_sent_back_with_a_reason_tells_the_agent_the_reason(provider, session, monkeypatch):
    answers(monkeypatch, lambda tool, arguments: Declined("Too many phases.  One is enough.") if tool == PROPOSE_TOOL else True)
    agent = builder(session)
    provider.replies = [propose(phases=PHASES), say("I will make it one phase.")]

    TestClient(app).post("/chat", json={"message": "Build the site.", "agent_id": str(agent.id), "plan_first": True})

    assert results(provider, 1)[-1] == f"Error: the user did not approve this {PROPOSE_TOOL} call, so it was not run. Their reason: Too many phases. One is enough."


def test_a_phase_sent_back_with_a_reason_goes_back_to_the_agent_with_it(provider, session, monkeypatch):
    said = iter([Declined("The header is missing."), True])  # sent back once, approved once the header is there
    answers(monkeypatch, lambda tool, arguments: next(said) if tool == "complete_phase" else True)
    agent = builder(session)
    provider.replies = [propose(phases=PHASES[1:2]), write("w1", "index.html"), done("Build", "d"), done("Build", "e"), say("Built, with the header.")]

    TestClient(app).post("/chat", json={"message": "Build the site.", "agent_id": str(agent.id)})

    assert results(provider, 3)[-1] == 'The user did not approve phase "Build", so it is not complete. They said: The header is missing. Change that, then call complete_phase again.'


def test_a_no_with_a_reason_is_still_a_no_everywhere_a_yes_or_no_is_asked():
    assert not Declined("because") and Declined("  spread   out ").reason == "spread out" and Declined().reason == ""

    async def scenario(reason):
        book = Approvals()
        waiting = asyncio.create_task(book.ask(AGENT, "write_file", {}))
        await asyncio.sleep(0)
        book.decide(book.pending(AGENT)[0]["id"], False, reason=reason)

        return await waiting

    with_reason, without = asyncio.run(scenario("Not that file.")), asyncio.run(scenario(None))

    assert not with_reason and with_reason.reason == "Not that file." and without is False


# A yes with changes to the plan.

def test_the_phases_of_a_proposed_plan_can_be_changed_as_it_is_approved():
    changed = edited(PHASES, [
        {"index": 0, "name": "Plan it", "review": True},
        {"index": 1, "instructions": "Build the page, with a header.", "review": False},
        {"index": 2, "remove": True},
        {"index": 9, "name": "Not there"},
        {"index": 0, "name": "   "},
    ])

    assert [(phase["name"], phase["gate"], phase["instructions"]) for phase in changed] == [
        ("Plan it", "approval", "Write the plan."), ("Build", "none", "Build the page, with a header."),
    ]
    assert PHASES[0]["name"] == "Plan" and len(PHASES) == 3  # the proposal that was asked about is not changed behind anyone's back
    assert edited(PHASES, [{"index": 0, "review": False}])[0]["gate"] == "none" and edited("not a list", [{"index": 0}]) == "not a list"


def test_a_phase_with_a_check_of_its_own_keeps_it_when_review_is_turned_off():
    checked = [{**PHASES[0], "gate": "command", "command": "pytest -q"}]

    assert edited(checked, [{"index": 0, "review": False}])[0]["gate"] == "command"
    assert edited(checked, [{"index": 0, "review": True}])[0]["gate"] == "approval"


def test_the_changes_are_made_to_what_the_tool_is_then_run_with():
    async def scenario():
        book = Approvals()
        arguments = {"name": "Site", "phases": [dict(phase) for phase in PHASES]}
        waiting = asyncio.create_task(book.ask(AGENT, PROPOSE_TOOL, arguments))
        await asyncio.sleep(0)
        book.decide(book.pending(AGENT)[0]["id"], True, edits=[{"index": 2, "remove": True}, {"index": 0, "review": True}])

        return await waiting, arguments

    answer, arguments = asyncio.run(scenario())

    assert answer is True and [(phase["name"], phase["gate"]) for phase in arguments["phases"]] == [("Plan", "approval"), ("Build", "approval")]


def test_the_card_can_send_a_reason_or_changes(session):
    client = TestClient(app)

    assert client.post("/approvals/not-waiting", json={"approved": False, "reason": "No."}).status_code == 404
    assert client.post("/approvals/not-waiting", json={"approved": True, "edits": [{"index": 0, "review": True}]}).status_code == 404
    assert client.post("/approvals/not-waiting", json={"approved": True, "edits": [{"index": -1}]}).status_code == 422
