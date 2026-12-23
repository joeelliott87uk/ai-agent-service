import uuid

import pytest
from fastapi.testclient import TestClient

from app.api import chat as chat_api
from app.persistence.database import get_session
from app.persistence.models import Agent, Approval, JobCost, PanelDoc, RunRecord
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import checkpoints
from app.runtime.approvals import lapse_waiting
from app.runtime.pricing import Budget
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from main import app

DOLLAR = {"input": 0, "cached": 0, "output": 25_000}  # one dollar at the price assumed for a model nobody has priced
PHASES = [
    {"name": "Plan", "instructions": "Write the plan.", "gate": "none", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
    {"name": "Build", "instructions": "Build it.", "gate": "none", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
    {"name": "Report", "instructions": "Say what was built.", "gate": "none", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
]


class Killed(BaseException):
    """The process dying under a run: not an error any part of the run can catch and tidy up after."""


def call(tool, **arguments):
    return ModelReply(tool_calls=[ToolCall(id=uuid.uuid4().hex[:6], name=tool, arguments=arguments)], usage=dict(DOLLAR))


def say(text):
    return ModelReply(message=text, usage=dict(DOLLAR))


def done(phase):
    return call("complete_phase", phase=phase, summary="Did it.")


@pytest.fixture
def job(session, monkeypatch):
    model = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    asked = []

    async def answer(agent_id, tool, arguments, run_id=None, worker=None, engine=None):
        asked.append(tool)

        return True

    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: model})
    monkeypatch.setattr(chat_api.approvals, "ask", answer)
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.", tools=["remember"], autonomous=True)
    session.add(agent)
    session.commit()

    yield TestClient(app), agent, model, asked

    app.dependency_overrides.clear()
    registry.clear_cache()


def the_run(session, agent):
    session.expire_all()

    return session.query(RunRecord).filter_by(agent_id=agent.id).one()


def plan_ticks(session):
    session.expire_all()

    return [item["done"] for item in session.query(PanelDoc).one().items]


def test_a_job_whose_server_dies_carries_on_with_its_plan_its_approvals_and_its_spend(job, session):
    client, agent, model, asked = job
    model.replies = [call("propose_workflow", name="Ship", scope="", phases=PHASES, max_changed_lines=0, assumptions=["Trade customers."], design={"basis": "", "references": []}), done("Plan")]
    original = model.complete

    async def dies_on_the_third(messages, tools, system=None):
        if not model.replies:
            raise Killed()

        return await original(messages, tools, system)

    model.complete = dies_on_the_third

    with pytest.raises(Killed):
        client.post("/chat", json={"message": "Build Greg's site.", "agent_id": str(agent.id), "budget_dollars": 4})

    record = the_run(session, agent)

    assert (record.status, record.phase, record.workflow["assumptions"]) == ("paused", 1, ["Trade customers."])
    assert plan_ticks(session) == [True, False, False] and asked == ["propose_workflow"]

    record.status = "running"  # and then the server itself goes, with the run still marked as under way
    session.add(Approval(id=uuid.uuid4().hex, agent_id=agent.id, run_id=record.id, worker="Atlas", tool="run_command", covers="run_command:off", arguments={}, status="approved", remember=True))  # allowed for the rest of the job
    session.add(Approval(id=uuid.uuid4().hex, agent_id=agent.id, run_id=record.id, worker="Atlas", tool="write_file", covers="write_file", arguments={}, status="waiting"))  # a card nobody had answered
    session.commit()

    chat_api.approvals.grants.clear(); chat_api.approvals.loaded.clear()  # a new process remembers nothing of its own

    assert checkpoints.recover_interrupted(session) == 1 and lapse_waiting(session) == 1
    assert chat_api.approvals.granted(agent.id, "run_command", {"command": "ls", "network": False}, run_id=record.id, engine=session.get_bind())  # still allowed, with no new card

    waiting = client.get(f"/agents/{agent.id}/paused").json()

    assert [(run["goal"], run["status"], run["spent"]) for run in waiting] == [("Build Greg's site.", "paused", 2.0)]

    model.complete = original
    model.replies = [done("Build"), done("Report"), say("Site built.")]
    reply = client.post("/chat", json={"message": "carry on", "agent_id": str(agent.id), "resume_run": str(record.id), "budget_dollars": 4}).json()

    assert reply["response"].startswith("Stopped: the job reached its budget of $4 (about $4.00 spent, $2.00 of it since it was carried on).")  # two dollars before, two after: one job, one budget
    assert reply["workflow"]["phase"] == 3 and reply["workflow"]["finished"] is True and plan_ticks(session) == [True, True, True]
    assert "complete_phase" in model.tool_names[-2] and "propose_workflow" not in model.tool_names[-2]  # it came back following its plan, not offered a new one
    assert "[Workflow phase 2 of 3: Build]" in f"{model.calls[-2]}{model.systems[-2]}"  # and was told where it had got to
    assert asked == ["propose_workflow"]  # nothing it had been allowed was asked again
    assert sorted(round(line.dollars, 2) for line in session.query(JobCost).all()) == [2.0, 2.0]  # each stretch billed once, nothing counted twice

    session.expire_all()
    kept = session.query(Approval).filter_by(status="approved", remember=True).count()

    assert kept == 1 and session.query(Approval).filter_by(status="lapsed").count() == 1


def test_a_job_that_reached_its_budget_is_given_the_same_amount_again_and_no_more(job, session):
    client, agent, model, _ = job
    model.replies = [call("remember", text="one"), call("remember", text="two"), say("unreached")]
    first = client.post("/chat", json={"message": "Build it", "agent_id": str(agent.id), "budget_dollars": 2}).json()

    assert first["response"].startswith("Stopped: the job reached its budget of $2 (about $2.00 spent).")

    model.replies = [call("remember", text="three"), call("remember", text="four"), say("unreached")]
    second = client.post("/chat", json={"message": "carry on", "agent_id": str(agent.id), "resume_run": first["run"]["id"], "budget_dollars": 2}).json()

    assert second["response"].startswith("Stopped: the job reached its budget of $4 (about $4.00 spent, $2.00 of it since it was carried on).")
    assert client.get(f"/agents/{agent.id}/paused").json()[0]["spent"] == 4.0


def test_what_is_left_of_a_budget_is_worked_out_from_what_was_spent():
    def left(earlier, amount=5):
        budget = Budget("fake-chat", amount)
        budget.carry(earlier)

        return budget.limit, budget.exceeded()

    assert left(0) == (5, False) and left(3.2) == (5, False)  # stopped or cut off part way: only what was left
    assert left(5.02) == (10, False) and left(6.5) == (10, False)  # reached it once, carried on, then cut off: still the second amount
    assert left(10.4) == (15, False)

    unlimited = Budget("fake-chat", None)
    unlimited.carry(40)

    assert unlimited.limit is None and unlimited.total == 40 and not unlimited.exceeded()


# --- the user can speak to an agent while it works, without stopping it ---

def test_a_working_agent_hears_what_the_user_says_at_its_next_step_and_carries_on(job, session):
    from app.runtime.loop import TOLD_MARK
    from app.runtime.runs import runs

    client, agent, model, _ = job
    model.replies = [call("remember", text="one"), call("remember", text="two"), say("Shipped at the next green.")]
    original = model.complete
    answered = {}

    async def spoken_to(messages, tools, system=None):
        if len(model.calls) == 1:  # the user speaks while the second step is under way
            answered["nothing"] = client.post(f"/agents/{uuid.uuid4()}/say", json={"message": "hello"}).status_code
            answered["empty"] = client.post(f"/agents/{agent.id}/say", json={"message": "  "}).status_code
            answered["said"] = client.post(f"/agents/{agent.id}/say", json={"message": "Stop removing at the next green and open the pull request."}).json()

        return await original(messages, tools, system)

    model.complete = spoken_to
    reply = client.post("/chat", json={"message": "Clean it all up", "agent_id": str(agent.id)}).json()

    assert answered == {"nothing": 404, "empty": 422, "said": {"waiting": 1}}
    assert reply["response"] == "Shipped at the next green." and len(reply["steps"]) == 2  # it was not stopped
    assert model.calls[2][-1] == {"role": "user", "content": f"{TOLD_MARK}\nStop removing at the next green and open the pull request."}  # heard before its third step
    assert not any(TOLD_MARK in str(message.get("content")) for message in model.calls[1])  # and not before it was said
    assert runs.current(agent.id) is None


def test_something_said_as_the_agent_gives_its_answer_is_not_lost(job, session):
    from app.runtime.loop import TOLD_MARK

    client, agent, model, _ = job
    model.replies = [say("All done."), say("Done, and the list is in the panel.")]
    original = model.complete

    async def spoken_to(messages, tools, system=None):
        reply = await original(messages, tools, system)

        if len(model.calls) == 1:  # said while the last answer was being written
            client.post(f"/agents/{agent.id}/say", json={"message": "Also list what is left."})

        return reply

    model.complete = spoken_to
    reply = client.post("/chat", json={"message": "Clean it all up", "agent_id": str(agent.id)}).json()

    assert reply["response"] == "Done, and the list is in the panel."
    assert model.calls[1][-1]["content"] == f"{TOLD_MARK}\nAlso list what is left."


def test_what_the_user_said_shows_in_the_feed():
    from app.runtime.runs import Run, hear, heard

    run = Run()

    assert hear(run, " Stop at green. ") == 1 and heard(run) == ["Stop at green."] and heard(run) == []

    run.record({"kind": "told", "text": "Stop at green."})

    assert run.events[-1] == {"kind": "told", "text": "Stop at green."}
