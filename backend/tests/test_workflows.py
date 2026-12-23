import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.chat import ChatRequest
from app.api.run_service import workflow_run
from app.persistence.database import get_session
from app.persistence.models import Agent, RunRecord, User, Workflow
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime.agents import run_agent
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from app.runtime.workflows import MAX_NUDGES, PROPOSE_TOOL, REOPEN_TOOL, TOOL_NAME, WorkflowRun, checked, proposal_tool, snapshot
from main import app

PLAN = {"name": "Plan", "instructions": "Write the plan to plan.md.", "gate": "none", "command": None}
BUILD = {"name": "Build", "instructions": "Build what the plan says.", "gate": "command", "command": "python3 test_app.py"}
REPORT = {"name": "Report", "instructions": "Tell the user what was built.", "gate": "approval", "command": None}
SHIP = {"name": "Ship it", "scope": "Only files under app/.", "phases": [PLAN, BUILD, REPORT]}


def done(phase, call_id="1"):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name=TOOL_NAME, arguments={"phase": phase, "summary": f"{phase} is done."})])


def say(text):
    return ModelReply(message=text)


def passing(output="Exit code 0.\nok"):
    calls = []

    async def run_command(command, workspace=None, timeout=None, dev=False):
        calls.append((command, workspace, dev))

        return output

    run_command.calls = calls

    return run_command


def flow(phase=0, save=None, run_command=None, workflow=SHIP):
    return WorkflowRun(workflow, phase, save, "the-workspace", run_command or passing())


# The phase engine.

def test_a_run_starts_in_the_first_phase_and_is_told_only_that_phase():
    run = flow()

    assert run.state() == {"name": "Ship it", "phase": 0, "phases": 3, "finished": False, "current": "Plan", "names": ["Plan", "Build", "Report"], "max_changed_lines": None}
    assert run.brief() == "[Workflow phase 1 of 3: Plan]\nWrite the plan to plan.md."
    assert "Build what the plan says" not in run.brief() + run.system_block()  # later instructions are not given early


def test_the_system_block_names_every_phase_and_the_scope_and_never_changes():
    run = flow()
    before = run.system_block()

    assert '"Ship it"' in before and "1. Plan\n2. Build\n3. Report" in before
    assert "Scope, which applies in every phase: Only files under app/." in before and TOOL_NAME in before

    asyncio.run(run.complete("Plan", "s"))

    assert run.system_block() == before  # so it stays in the provider's cache
    assert "Scope" not in flow(workflow={**SHIP, "scope": None}).system_block()


def test_completing_a_phase_moves_on_saves_the_place_and_gives_the_next_instructions():
    saved = []
    run = flow(save=saved.append)

    reply = asyncio.run(run.complete("Plan", "Wrote the plan."))

    assert reply == 'Phase "Plan" is complete.\n\n[Workflow phase 2 of 3: Build]\nBuild what the plan says. Before the next phase starts, this check must succeed: python3 test_app.py'
    assert saved == [1] and run.state()["current"] == "Build"


def test_a_phase_cannot_be_skipped_or_finished_out_of_turn():
    saved = []
    run = flow(save=saved.append)

    reply = asyncio.run(run.complete("Report", "Skipping ahead."))

    assert reply == 'Error: the phase in hand is "Plan", not "Report". Finish that one first.'
    assert saved == [] and run.phase == 0


def test_a_command_gate_holds_the_phase_until_the_command_succeeds():
    saved = []
    failing = passing("Exit code 1.\nAssertionError: 2 != 3")
    run = flow(1, saved.append, failing)

    reply = asyncio.run(run.complete("Build", "Built it."))

    assert reply.startswith("The check for this phase failed, so it is not complete.") and "$ python3 test_app.py\nExit code 1.\nAssertionError: 2 != 3" in reply
    assert failing.calls == [("python3 test_app.py", "the-workspace", True)] and saved == [] and run.phase == 1

    run.run_command = passing()

    assert asyncio.run(run.complete("Build", "Fixed it.")).startswith('Phase "Build" is complete.')
    assert saved == [2] and "The user must approve this phase" in run.brief()


def test_only_an_approval_phase_asks_the_user_and_only_for_the_phase_in_hand():
    assert not flow(0).needs_approval({"phase": "Plan", "summary": "s"})
    assert flow(2).needs_approval({"phase": "Report", "summary": "s"})
    assert not flow(2).needs_approval({"phase": "Plan", "summary": "s"})  # a wrong name is refused by the tool itself, with no card
    assert not flow(3).needs_approval({"phase": "Report", "summary": "s"})


def test_after_the_last_phase_the_workflow_is_finished():
    saved = []
    run = flow(2, saved.append)

    reply = asyncio.run(run.complete("Report", "Reported."))

    assert reply == 'Phase "Report" is complete.\n\nEvery phase of the workflow is complete. Give the user your final report now.'
    assert run.finished and run.current is None and saved == [3]
    assert run.state() == {"name": "Ship it", "phase": 3, "phases": 3, "finished": True, "current": None, "names": ["Plan", "Build", "Report"], "max_changed_lines": None}
    assert asyncio.run(run.complete("Report", "again")) == "Every phase is already complete. Give the user your final report."


def test_a_saved_place_outside_the_workflow_is_brought_back_inside():
    assert flow(99).finished and flow(-4).phase == 0


def test_a_run_keeps_a_copy_of_its_workflow():
    workflow = Workflow(name="Ship it", scope="", phases=[dict(PLAN)])

    copy = snapshot(workflow)
    workflow.phases[0]["name"] = "Changed later"

    assert copy == {"name": "Ship it", "scope": None, "phases": [PLAN], "max_changed_lines": None}


# A workflow through the real agent loop.

def run(provider, workflow_run, **options):
    return asyncio.run(run_agent("Ship the feature.", provider=provider, system="Be precise.", workflow=workflow_run, **options))


def test_an_agent_works_through_the_phases_in_order():
    provider = FakeProvider([done("Plan", "1"), done("Build", "2"), done("Report", "3"), say("All shipped.")])
    workflow_run = flow()

    async def approve(tool, arguments):
        return True

    result = run(provider, workflow_run, approve=approve)

    assert result.text == "All shipped." and workflow_run.finished
    assert [step["tool"] for step in result.steps] == [TOOL_NAME] * 3
    assert provider.calls[0][0]["content"] == "Ship the feature.\n\n[Workflow phase 1 of 3: Plan]\nWrite the plan to plan.md."
    assert provider.systems[0].startswith("Be precise.\n\nYou are following a workflow") and len(set(provider.systems)) == 1
    assert TOOL_NAME in provider.tool_names[0]
    assert "[Workflow phase 2 of 3: Build]" in result.steps[0]["result"]


def test_a_phase_that_needs_approval_waits_for_the_user():
    asked = []

    async def refuse(tool, arguments):
        asked.append((tool, arguments))

        return False

    provider = FakeProvider([done("Report"), say("Waiting for your approval.")] + [say("Still waiting.")] * MAX_NUDGES)
    workflow_run = flow(2)

    result = run(provider, workflow_run, approve=refuse)

    assert asked == [(TOOL_NAME, {"phase": "Report", "summary": "Report is done."})]
    assert "did not approve" in result.steps[0]["result"] and not workflow_run.finished and workflow_run.phase == 2


def test_an_agent_with_few_tools_can_still_follow_a_workflow():
    provider = FakeProvider([done("Plan"), say("Stopping here.")] + [say("Done.")] * MAX_NUDGES)
    workflow_run = flow()

    result = run(provider, workflow_run, allowed_tools=["web_fetch"])

    assert provider.tool_names[0] == ["web_fetch", TOOL_NAME, REOPEN_TOOL]
    assert result.steps[0]["result"].startswith('Phase "Plan" is complete.') and workflow_run.phase == 1


def test_an_agent_that_stops_part_way_is_told_to_carry_on():
    provider = FakeProvider([say("I think that is everything."), done("Plan"), done("Build", "2"), done("Report", "3"), say("Now it is done.")])
    workflow_run = flow(workflow={**SHIP, "phases": [PLAN, {**BUILD, "gate": "none"}, {**REPORT, "gate": "none"}]})

    result = run(provider, workflow_run)

    assert result.text == "Now it is done." and workflow_run.finished and len(result.steps) == 3
    nudge = provider.calls[1][-1]
    assert nudge == {"role": "user", "content": f"The workflow is not finished. You are in phase 1 of 3, Plan. Carry on with it, and call {TOOL_NAME} when it is done."}
    assert sum(1 for entry in result.trace if entry["kind"] == "model") == 5  # the work before the nudge is kept in the record


def test_the_nudging_gives_up_after_a_couple_of_tries():
    provider = FakeProvider([say("Done.")] * (MAX_NUDGES + 1))
    workflow_run = flow()

    result = run(provider, workflow_run)

    assert len(provider.calls) == MAX_NUDGES + 1 and not workflow_run.finished and result.text == "Done."


def test_a_run_that_was_stopped_is_not_nudged():
    provider = FakeProvider([ModelReply(tool_calls=[ToolCall(id=str(n), name="read_file", arguments={"path": f"{n}.txt"})]) for n in range(3)])
    workflow_run = flow()

    result = run(provider, workflow_run, max_steps=2)

    assert result.stopped_early and len(provider.calls) == 2


def test_without_a_workflow_a_run_is_as_it_was():
    provider = FakeProvider([say("Hello.")])

    result = asyncio.run(run_agent("Hi", provider=provider, system="Be precise."))

    assert result.text == "Hello." and provider.calls[0][0]["content"] == "Hi" and provider.systems == ["Be precise."]
    assert TOOL_NAME not in provider.tool_names[0]


# Chat, and the place a run has reached.

@pytest.fixture
def provider(session, monkeypatch):
    fake = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def save_agent(session, owner=None):
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.", owner_id=owner)
    session.add(agent)
    session.commit()

    return agent


def save_workflow(session, owner=None, phases=None):
    workflow = Workflow(name="Ship it", scope=None, owner_id=owner, phases=phases or [dict(PLAN), {**REPORT, "gate": "none"}])
    session.add(workflow)
    session.commit()

    return workflow


def test_a_chat_follows_the_workflow_it_was_given_and_reports_where_it_got_to(provider, session):
    agent, workflow = save_agent(session), save_workflow(session)
    provider.replies = [done("Plan"), say("Planned. Stopping for today.")] + [say("Stopping.")] * MAX_NUDGES

    reply = TestClient(app).post("/chat", json={"message": "Ship it", "agent_id": str(agent.id), "workflow_id": str(workflow.id)}).json()

    assert reply["workflow"] == {"name": "Ship it", "phase": 1, "phases": 2, "finished": False, "current": "Report", "names": ["Plan", "Report"], "max_changed_lines": None}

    session.expire_all()
    record = session.get(RunRecord, uuid.UUID(reply["run"]["id"]))

    assert record.phase == 1 and record.workflow["phases"][0]["name"] == "Plan"


def test_a_chat_without_a_workflow_reports_none_and_an_unknown_one_is_not_found(provider, session):
    agent = save_agent(session)
    provider.replies = [say("Hello.")]
    client = TestClient(app)

    assert client.post("/chat", json={"message": "hi", "agent_id": str(agent.id)}).json()["workflow"] is None
    assert client.post("/chat", json={"message": "hi", "agent_id": str(agent.id), "workflow_id": str(uuid.uuid4())}).status_code == 404
    assert client.post("/chat/start", json={"message": "hi", "agent_id": str(agent.id), "workflow_id": str(uuid.uuid4())}).status_code == 404


def test_a_resumed_run_carries_on_in_the_phase_it_had_reached_with_the_copy_it_started_with(session):
    agent, workflow = save_agent(session), save_workflow(session)
    record = RunRecord(agent_id=agent.id, goal="Ship it", status="paused", workflow=snapshot(workflow), phase=1)
    session.add(record)
    session.commit()
    workflow.phases = [{**PLAN, "name": "Rewritten since"}]
    session.commit()

    resumed = workflow_run(session, ChatRequest(message="Ship it", agent_id=agent.id, resume_run=record.id, workflow_id=workflow.id), record.id, "w")

    assert resumed.state() == {"name": "Ship it", "phase": 1, "phases": 2, "finished": False, "current": "Report", "names": ["Plan", "Report"], "max_changed_lines": None}

    asyncio.run(resumed.complete("Report", "Reported."))
    session.expire_all()

    assert session.get(RunRecord, record.id).phase == 2


def test_a_run_with_no_workflow_has_none(session):
    agent = save_agent(session)
    record = RunRecord(agent_id=agent.id, goal="hi", status="running")
    session.add(record)
    session.commit()

    assert workflow_run(session, ChatRequest(message="hi", agent_id=agent.id), record.id, "w") is None


# Writing workflows.

def body(**changes):
    return {"name": "Ship it", "description": "How we ship.", "scope": "Only app/.", "phases": [PLAN, BUILD, REPORT], **changes}


def test_a_workflow_can_be_written_read_changed_and_deleted(provider, session):
    client = TestClient(app)

    made = client.post("/workflows", json=body())

    assert made.status_code == 201
    workflow = made.json()
    assert (workflow["name"], workflow["scope"], len(workflow["phases"])) == ("Ship it", "Only app/.", 3)
    assert workflow["phases"][1] == BUILD and workflow["phases"][0]["command"] is None
    assert client.get("/workflows").json() == [workflow] and client.get(f"/workflows/{workflow['id']}").json() == workflow

    changed = client.put(f"/workflows/{workflow['id']}", json=body(name="Ship faster", scope="", phases=[PLAN])).json()

    assert (changed["name"], changed["scope"], len(changed["phases"])) == ("Ship faster", None, 1)
    assert client.delete(f"/workflows/{workflow['id']}").status_code == 204
    assert client.get("/workflows").json() == [] and client.get(f"/workflows/{workflow['id']}").status_code == 404


@pytest.mark.parametrize("bad", [
    body(name="  "),
    body(phases=[]),
    body(phases=[PLAN] * 2),  # two phases with one name
    body(phases=[{**PLAN, "name": "plan"}, PLAN]),
    body(phases=[{**BUILD, "command": None}]),  # a command gate with no command
    body(phases=[{**PLAN, "gate": "vibes"}]),
    body(phases=[{**PLAN, "instructions": ""}]),
    body(phases=[{**PLAN, "name": f"Phase {n}"} for n in range(21)]),
    body(extra="field"),
])
def test_a_workflow_that_makes_no_sense_is_refused(provider, bad):
    assert TestClient(app).post("/workflows", json=bad).status_code == 422


def test_a_command_is_only_kept_for_a_command_gate(provider):
    made = TestClient(app).post("/workflows", json=body(phases=[{**PLAN, "command": "rm -rf /"}])).json()

    assert made["phases"][0]["command"] is None


def test_with_sign_in_on_a_workflow_belongs_to_whoever_wrote_it(provider, session, monkeypatch):
    from app.auth.sessions import COOKIE, start_session

    monkeypatch.setenv("AUTH", "on")
    joe, sam = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([joe, sam])
    session.commit()

    def client(user=None):
        made = TestClient(app)

        if user is not None:
            made.cookies.set(COOKIE, start_session(session, user))

        return made

    workflow = client(joe).post("/workflows", json=body()).json()
    path = f"/workflows/{workflow['id']}"

    assert client(joe).get("/workflows").json() == [workflow] and client(sam).get("/workflows").json() == []
    assert client(sam).get(path).status_code == 404
    assert client(sam).put(path, json=body(name="Mine now")).status_code == 404
    assert client(sam).delete(path).status_code == 404
    assert client().get("/workflows").status_code == 401 and client().post("/workflows", json=body()).status_code == 401

    sams_agent = save_agent(session, owner=sam.id)
    chat = {"message": "Ship it", "agent_id": str(sams_agent.id), "workflow_id": workflow["id"]}

    assert client(sam).post("/chat", json=chat).status_code == 404  # nobody can run an agent on someone else's workflow
    assert client(sam).post("/chat/start", json=chat).status_code == 404
    assert client(joe).get(path).json()["name"] == "Ship it"


# Staying on the plan in a long run, and showing where the run is while it works.

def test_a_phases_instructions_are_never_shortened_however_long_the_run_gets():
    from app.runtime.loop import KEEP_RECENT, SHRINK_ABOVE, compact

    long_phase = {**PLAN, "instructions": "Follow every rule below. " + "rule " * 600}
    brief = flow(workflow={**SHIP, "phases": [PLAN, long_phase]}, phase=1).brief()
    messages = [{"role": "tool", "tool_call_id": "0", "content": f'Phase "Plan" is complete.\n\n{brief}'}]
    messages += [{"role": "tool", "tool_call_id": str(n), "content": "x" * (SHRINK_ABOVE + 500)} for n in range(1, KEEP_RECENT + 3)]

    compact(messages)

    assert len(brief) > SHRINK_ABOVE and messages[0]["content"].endswith(brief)  # the plan is whole
    assert "more characters of this older output were removed" in messages[1]["content"]  # ordinary old output is still shortened


def test_a_run_in_progress_reports_its_phase(provider, session):
    from app.runtime.runs import Run

    run = Run()

    assert "workflow" not in run.snapshot()

    run.workflow = flow(1)

    assert run.snapshot()["workflow"] == {"name": "Ship it", "phase": 1, "phases": 3, "finished": False, "current": "Build", "names": ["Plan", "Build", "Report"], "max_changed_lines": None}


# The limit on how much a job may change.

def limited(limit, size, phase=0):
    return WorkflowRun({**SHIP, "max_changed_lines": limit}, phase, None, "w", passing(), changed_lines=lambda: size)


def test_a_job_over_its_change_limit_cannot_complete_a_phase():
    run = limited(100, 4000)

    reply = asyncio.run(run.complete("Plan", "Rewrote everything."))

    assert reply.startswith("This job has changed 4000 lines, which is over the limit of 100 the user set, so the phase is not complete.")
    assert "revert_to_checkpoint" in reply and run.phase == 0


def test_a_job_within_its_limit_carries_on_and_the_limit_is_told_up_front():
    run = limited(100, 100)

    assert asyncio.run(run.complete("Plan", "A small fix.")).startswith('Phase "Plan" is complete.')
    assert "at most 100 lines in total" in run.system_block() and run.state()["max_changed_lines"] == 100


def test_with_no_limit_or_no_way_to_measure_nothing_is_held_back():
    assert asyncio.run(limited(None, 99999).complete("Plan", "s")).startswith('Phase "Plan" is complete.')
    assert asyncio.run(limited(100, None).complete("Plan", "s")).startswith('Phase "Plan" is complete.')
    assert "lines in total" not in flow().system_block()


def test_changed_lines_are_counted_against_the_workspace_before_the_runs_first_change(tmp_path):
    from app.runtime.snapshots import Snapshots

    workspace = tmp_path / "agent"
    workspace.mkdir()
    (workspace / "app.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    snapshots = Snapshots(workspace, uuid.uuid4())

    if not snapshots.available():
        pytest.skip("git is not installed")

    assert snapshots.changed_lines() == 0  # nothing has been changed by this run yet

    snapshots.take("before the first edit")
    (workspace / "app.py").write_text("one\nTWO\nthree\nfour\n", encoding="utf-8")
    (workspace / "new.py").write_text("a\nb\n", encoding="utf-8")

    assert snapshots.changed_lines() == 5  # one line replaced (2), one added (1), two in a new file (2)

    (workspace / "app.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (workspace / "new.py").unlink()

    assert snapshots.changed_lines() == 0  # putting it back brings the count back down


def test_a_job_can_set_its_own_limit_over_the_workflows(session):
    agent, workflow = save_agent(session), save_workflow(session)
    workflow.max_changed_lines = 500
    session.commit()

    def started(**extra):
        record = RunRecord(agent_id=agent.id, goal="g", status="running")
        session.add(record)
        session.commit()

        return workflow_run(session, ChatRequest(message="g", agent_id=agent.id, workflow_id=workflow.id, **extra), record.id, "w").limit

    assert started() == 500 and started(max_changed_lines=50) == 50 and started(max_changed_lines=0) is None


def test_a_workflow_saves_its_change_limit_and_refuses_one_that_makes_no_sense(provider):
    client = TestClient(app)

    made = client.post("/workflows", json=body(max_changed_lines=200)).json()

    assert made["max_changed_lines"] == 200 and client.post("/workflows", json=body()).json()["max_changed_lines"] is None
    assert client.put(f"/workflows/{made['id']}", json=body(max_changed_lines=None)).json()["max_changed_lines"] is None
    assert client.post("/workflows", json=body(max_changed_lines=0)).status_code == 422
    assert client.post("/chat", json={"message": "x", "agent_id": str(uuid.uuid4()), "max_changed_lines": -1}).status_code == 422


# Going back a phase.

def back(phase, reason, call_id="b"):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name=REOPEN_TOOL, arguments={"phase": phase, "reason": reason})])


def test_a_run_can_step_back_to_an_earlier_phase_with_a_reason():
    saved = []
    run = flow(phase=1, save=saved.append)

    answer = asyncio.run(run.reopen("Plan", "The API has no bulk endpoint, so the plan cannot work."))

    assert run.phase == 0 and saved == [0] and run.reopened == 1
    assert answer.startswith('Phase "Plan" is open again, because: The API has no bulk endpoint, so the plan cannot work.')
    assert "Every check and approval from here on applies again." in answer and "1 of 3: Plan]\nWrite the plan to plan.md." in answer


def test_only_an_earlier_phase_can_be_reopened_and_only_with_a_reason():
    run = flow(phase=1)

    assert asyncio.run(run.reopen("Build", "x")) == 'Error: "Build" is not an earlier phase. It is the phase in hand.'
    assert asyncio.run(run.reopen("Report", "x")).startswith('Error: "Report" is not an earlier phase. Finish the phase in hand')
    assert asyncio.run(run.reopen("Deploy", "x")) == 'Error: there is no phase called "Deploy". The phases are: Plan, Build, Report.'
    assert asyncio.run(run.reopen("Plan", "  ")) == "Error: say why the phase has to be done again."
    assert run.phase == 1 and run.reopened == 0


def test_a_finished_workflow_can_still_be_reopened():
    run = flow(phase=3)

    assert asyncio.run(run.reopen("Build", "The report showed a test was skipped.")).startswith('Phase "Build" is open again')
    assert run.phase == 1 and not run.finished


def test_the_checks_and_approvals_apply_again_on_the_way_forward():
    commands, asked = [], []

    async def check(command, workspace=None, timeout=None, dev=False):
        commands.append(command)

        return "Exit code 0.\nok"

    async def approve(tool, arguments):
        asked.append((tool, arguments["phase"]))

        return True

    workflow = {**SHIP, "phases": [{**PLAN, "gate": "approval"}, BUILD, {**REPORT, "gate": "none"}]}
    provider = FakeProvider([
        done("Plan", "1"), back("Plan", "The build showed the plan was wrong."), done("Plan", "2"), done("Build", "3"), done("Report", "4"), say("Shipped."),
    ])
    workflow_run = flow(workflow=workflow, run_command=check)

    result = run(provider, workflow_run, approve=approve)

    assert result.text == "Shipped." and workflow_run.finished and workflow_run.reopened == 1
    assert asked == [(TOOL_NAME, "Plan"), (TOOL_NAME, "Plan")]  # the changed plan was approved again
    assert commands == ["python3 test_app.py"]
    assert result.steps[1]["result"].startswith('Phase "Plan" is open again, because: The build showed the plan was wrong.')


def test_an_agent_is_told_it_may_go_back_and_a_one_phase_workflow_has_no_way_back():
    run = flow()
    alone = flow(workflow={**SHIP, "phases": [PLAN]})

    assert f"call {REOPEN_TOOL} with that phase's name and the reason" in run.system_block() and [tool.name for tool in run.tools()] == [TOOL_NAME, REOPEN_TOOL]
    assert REOPEN_TOOL not in alone.system_block() and [tool.name for tool in alone.tools()] == [TOOL_NAME]


def test_reopening_a_phase_never_needs_the_users_approval_itself():
    run = flow(phase=1)

    assert not next(tool for tool in run.tools() if tool.name == REOPEN_TOOL).needs_approval


# A workflow the agent proposes itself.

PROPOSED = {
    "name": "Build the site", "scope": "Only files in this project.", "max_changed_lines": 0, "assumptions": [], "design": {"basis": "", "references": []},
    "phases": [
        {"name": "Plan", "instructions": "Write the site plan.", "gate": "approval", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
        {"name": "Build", "instructions": "Build the pages.", "gate": "none", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
    ],
}


def propose(call_id="p", **changes):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name=PROPOSE_TOOL, arguments={**PROPOSED, **changes})])


def job(provider, answer=True, **options):
    """A job given no workflow, whose agent may propose one. Returns (result, what was asked, the workflow adopted or None)."""
    asked, adopted = [], []

    async def approve(tool, arguments):
        asked.append(tool)

        return answer

    def adopt(definition):
        adopted.append(WorkflowRun(definition, 0, None, None))

        return adopted[-1]

    result = asyncio.run(run_agent("Build Greg's site.", provider=provider, system="Be precise.", allowed_tools=["web_fetch"], approve=approve, adopt=adopt, **options))

    return result, asked, adopted[0] if adopted else None


def test_a_job_with_no_workflow_is_offered_the_way_to_propose_one():
    provider = FakeProvider([say("Done.")])
    job(provider)

    assert provider.tool_names[0] == ["web_fetch", PROPOSE_TOOL]  # and nothing to complete a phase with, since there are none yet
    assert "workflow" not in (provider.systems[0] or "")


def test_a_proposal_always_goes_to_the_user():
    assert proposal_tool(lambda definition: None).needs_approval is True


def test_an_approved_proposal_is_followed_like_any_workflow():
    provider = FakeProvider([propose(), done("Plan", "1"), done("Build", "2"), say("Site built.")])

    result, asked, workflow = job(provider)

    assert asked == [PROPOSE_TOOL, TOOL_NAME]  # the proposal itself, then the approval gate it set after Plan
    assert result.text == "Site built." and workflow.finished and workflow.name == "Build the site"
    assert result.steps[0]["result"].startswith('Approved. This job now follows the workflow "Build the site": Plan > Build.')
    assert "1 of 2: Plan]\nWrite the site plan." in result.steps[0]["result"]  # it is handed its first phase at once
    assert provider.tool_names[1] == ["web_fetch", TOOL_NAME, REOPEN_TOOL]  # from the very next step it can only go forward through the phases
    assert "Only files in this project." in provider.systems[1] and provider.systems[0] == "Be precise."


def test_once_adopted_the_agent_cannot_finish_before_the_phases_are_done():
    provider = FakeProvider([propose(), done("Plan", "1"), say("All finished!"), done("Build", "2"), say("Site built.")])

    result, _, workflow = job(provider)
    nudge = next(m["content"] for m in provider.calls[-1] if m["role"] == "user" and "The workflow is not finished" in m["content"])

    assert nudge.startswith("The workflow is not finished. You are in phase 2 of 2, Build.") and workflow.finished and result.text == "Site built."


def test_a_proposal_the_user_turns_down_changes_nothing():
    provider = FakeProvider([propose(), say("I will just build it, then.")])

    result, asked, workflow = job(provider, answer=False)

    assert asked == [PROPOSE_TOOL] and workflow is None and result.text == "I will just build it, then."
    assert provider.tool_names[1] == ["web_fetch", PROPOSE_TOOL]  # no workflow in force, and it may propose another


@pytest.mark.parametrize("changes, why", [
    ({"name": " "}, "the workflow needs a name"),
    ({"phases": []}, "a workflow has between 1 and 20 phases"),
    ({"phases": [{"name": "Plan", "instructions": "", "gate": "none", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0}]}, "phase 1 needs a name and instructions"),
    ({"phases": [{"name": "Plan", "instructions": "x", "gate": "vote", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0}]}, "the gate of phase 1 must be one of: none, approval, command"),
    ({"phases": [{"name": "Plan", "instructions": "x", "gate": "command", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0}]}, "phase 1 has a command gate but no command to run"),
    ({"phases": [{"name": "Plan", "instructions": "x", "gate": "none", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0}, {"name": "plan", "instructions": "y", "gate": "none", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0}]}, "every phase needs a different name"),
    ({"max_changed_lines": 100_001}, "the change limit must be between 1 and 100000 lines, or 0 for none"),
])
def test_a_proposal_that_does_not_make_a_workflow_is_sent_back(changes, why):
    arguments = {**PROPOSED, **changes}

    assert checked(arguments["name"], arguments["scope"], arguments["phases"], arguments["max_changed_lines"]) == (None, why)

    provider = FakeProvider([propose(**changes), say("Oh.")])
    result, _, workflow = job(provider)

    assert workflow is None and result.steps[0]["result"].startswith("Error:")  # sent back with the reason, and nothing comes into force


def test_a_proposal_is_tidied_into_the_shape_a_run_keeps():
    workflow, problem = checked(" Ship ", "", [{"name": " Test ", "instructions": " Run them. ", "gate": "COMMAND", "command": " pytest "}, {"name": "Tell", "instructions": "Report.", "gate": "none", "command": "ignored"}], 300)

    assert problem is None and workflow == {
        "name": "Ship", "scope": None, "max_changed_lines": 300,
        "phases": [{"name": "Test", "instructions": "Run them.", "gate": "command", "command": "pytest", "checks": [], "look": False, "review": False, "handover_command": None, "handover_port": None}, {"name": "Tell", "instructions": "Report.", "gate": "none", "command": None, "checks": [], "look": False, "review": False, "handover_command": None, "handover_port": None}],
    }


def test_a_job_that_was_given_a_workflow_cannot_propose_another():
    provider = FakeProvider([say("Thinking.")] * (1 + MAX_NUDGES))

    asyncio.run(run_agent("Ship it.", provider=provider, allowed_tools=["web_fetch"], workflow=flow(), adopt=lambda definition: None))

    assert PROPOSE_TOOL not in provider.tool_names[0]


def test_helpers_and_builders_work_inside_a_workflow_adopted_part_way_through():
    class Crew:
        workflow = None
        may_recruit = may_assign = False

    swarm, team = Crew(), Crew()
    provider = FakeProvider([propose(), done("Plan", "1"), done("Build", "2"), say("Built.")])

    _, _, workflow = job(provider, swarm=swarm, team=team)

    assert swarm.workflow is workflow and team.workflow is workflow


def test_in_a_chat_an_approved_proposal_is_saved_with_the_run(provider, session, monkeypatch):
    from app.api import chat as chat_api

    async def yes(agent_id, tool, arguments, **asking):
        return True

    monkeypatch.setattr(chat_api.approvals, "ask", yes)
    agent = save_agent(session)
    agent.autonomous = True
    session.commit()
    provider.replies = [propose(), done("Plan", "1"), say("Stopping for today.")] + [say("Stopping.")] * MAX_NUDGES

    reply = TestClient(app).post("/chat", json={"message": "Build Greg's site.", "agent_id": str(agent.id)}).json()

    assert reply["workflow"] == {"name": "Build the site", "phase": 1, "phases": 2, "finished": False, "current": "Build", "names": ["Plan", "Build"], "max_changed_lines": None}

    session.expire_all()
    record = session.get(RunRecord, uuid.UUID(reply["run"]["id"]))

    assert record.phase == 1 and record.workflow["scope"] == "Only files in this project." and [p["gate"] for p in record.workflow["phases"]] == ["approval", "none"]
    assert PROPOSE_TOOL in provider.tool_names[0] and "call propose_workflow before you build anything" in provider.systems[0]


def test_only_an_agent_trusted_with_long_jobs_is_offered_it_in_a_chat(provider, session):
    agent = save_agent(session)
    provider.replies = [say("Hello.")]

    TestClient(app).post("/chat", json={"message": "hi", "agent_id": str(agent.id)})

    assert PROPOSE_TOOL not in provider.tool_names[0]


def test_a_proposal_carries_what_the_agent_is_assuming_for_the_user_to_read():
    asked = []

    async def approve(tool, arguments):
        asked.append(arguments)

        return True

    provider = FakeProvider([propose(assumptions=["Greg is a real client, so the site is a draft for his review."]), done("Plan", "1"), done("Build", "2"), say("Built.")])
    asyncio.run(run_agent("Build the site.", provider=provider, approve=approve, adopt=lambda workflow: WorkflowRun(workflow)))
    tool = proposal_tool(lambda workflow: None)

    assert asked[0]["assumptions"] == ["Greg is a real client, so the site is a draft for his review."]
    assert "assumptions" in tool.parameters["required"] and "change the whole result" in tool.parameters["properties"]["assumptions"]["description"]


def test_a_phase_waiting_for_approval_shows_the_files_made_since_the_last_one(provider, session, monkeypatch):
    from app.api import chat as chat_api

    asked = []

    async def yes(agent_id, tool, arguments, **asking):
        asked.append((tool, dict(arguments)))

        return True

    def write(call_id, path):
        return ModelReply(tool_calls=[ToolCall(id=call_id, name="write_file", arguments={"path": path, "content": f"{path}\n", "overwrite": False})])

    monkeypatch.setattr(chat_api.approvals, "ask", yes)
    agent = save_agent(session)
    agent.autonomous, agent.tools = True, ["read_file", "write_file"]
    session.commit()
    both_gated = propose(phases=[
        {"name": "Plan", "instructions": "Write the plan.", "gate": "approval", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
        {"name": "Build", "instructions": "Build the page.", "gate": "approval", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
    ])
    provider.replies = [both_gated, write("w1", "PLAN.md"), write("w2", "art/greg.txt"), done("Plan", "1"), write("w3", "index.html"), done("Build", "2"), say("Built.")]

    TestClient(app).post("/chat", json={"message": "Build Greg's site.", "agent_id": str(agent.id)})
    phases = [arguments for tool, arguments in asked if tool == TOOL_NAME]

    assert [sorted(arguments["made"]) for arguments in phases] == [["PLAN.md", "art/greg.txt"], ["index.html"]]
    assert phases[0]["summary"] == "Plan is done."  # what the agent said is still there beside the files


# --- a plan the harness holds: acceptance checks, a look at the pages, and the plan kept for the user ---

from app.runtime import panel as side_panel  # noqa: E402
from app.runtime.workflows import commands_of, needs_of  # noqa: E402

TESTED = {"name": "Build", "instructions": "Build the pages.", "gate": "approval", "command": None, "checks": ["npm test", "npm run build", "npm run lint"], "look": True}


def checking(outcomes, approve=None, phases=None):
    ran = []

    async def run_command(command, **options):
        ran.append(command)

        return outcomes.get(command, "Exit code 0.\nok")

    run = WorkflowRun({"name": "Ship", "scope": "Only the site folder.", "phases": phases or [TESTED, {**REPORT, "gate": "none"}], "assumptions": ["It is for trade customers."]}, run_command=run_command)
    run.approve = approve

    return run, ran


def test_a_milestone_closes_only_when_every_one_of_its_checks_passes():
    asked = []

    async def approve(tool, arguments, **more):
        asked.append(arguments["phase"])

        return True

    run, ran = checking({"npm run build": "Exit code 1.\nType error in app.tsx"}, approve)
    run.note_look()
    failed = asyncio.run(run.complete("Build", "Built it."))

    assert failed.startswith("The check for this phase failed, so it is not complete.") and "$ npm run build\nExit code 1.\nType error in app.tsx" in failed
    assert ran == ["npm test", "npm run build"] and run.phase == 0 and asked == []  # stopped at the first failure, and the user was not troubled with it

    run, ran = checking({}, approve)
    unseen = asyncio.run(run.complete("Build", "Built it."))

    assert "you have not looked at one since it began" in unseen and run.phase == 0 and asked == [] and ran == ["npm test", "npm run build", "npm run lint"]

    run.note_look()

    assert asyncio.run(run.complete("Build", "Built it.")).startswith('Phase "Build" is complete.') and asked == ["Build"] and run.phase == 1


def test_the_user_is_asked_only_after_the_checks_and_a_no_keeps_the_phase_open():
    order = []

    async def approve(tool, arguments, **more):
        order.append("asked")

        return False

    run, ran = checking({}, approve)
    run.note_look()
    original = run.run_command

    async def noting(command, **options):
        order.append(command)

        return await original(command, **options)

    run.run_command = noting
    said = asyncio.run(run.complete("Build", "Built it."))

    assert order == ["npm test", "npm run build", "npm run lint", "asked"] and run.phase == 0
    assert said == 'The user did not approve phase "Build", so it is not complete. Ask what they want changed, do it, and call complete_phase again.'
    assert run.needs_approval({"phase": "Build"}) is False  # the loop does not ask a second time


def test_a_look_counts_only_for_the_phase_it_was_taken_in():
    both = [{**TESTED, "gate": "none", "checks": []}, {**TESTED, "name": "Polish", "gate": "none", "checks": []}]
    run, _ = checking({}, phases=both)
    run.note_look()

    assert asyncio.run(run.complete("Build", "x")).startswith('Phase "Build" is complete.')
    assert "you have not looked at one since it began" in asyncio.run(run.complete("Polish", "x"))  # the earlier look does not carry over


def test_what_a_phase_needs_is_said_in_its_brief_and_in_the_plan():
    run, _ = checking({})

    assert commands_of(TESTED) == ["npm test", "npm run build", "npm run lint"] and commands_of(BUILD) == ["python3 test_app.py"]
    assert needs_of(TESTED) == ["`npm test` succeeds", "`npm run build` succeeds", "`npm run lint` succeeds", "the pages are looked at in the browser", "the design critic finds nothing against them", "you approve it"]
    assert "each of these checks must succeed:\n$ npm test\n$ npm run build\n$ npm run lint\nIt makes pages a person will see" in run.brief()

    plan = run.plan()

    assert plan["title"] == "Plan: Ship" and plan["items"] == [{"text": "1. Build", "done": False}, {"text": "2. Report", "done": False}]
    assert "**Scope:** Only the site folder." in plan["content"] and "- It is for trade customers." in plan["content"]
    assert "### 1. Build (in hand)\n\nBuild the pages.\n\nCloses when: `npm test` succeeds; `npm run build` succeeds; `npm run lint` succeeds; the pages are looked at in the browser; the design critic finds nothing against them; you approve it." in plan["content"]
    assert "### 2. Report (to come)" in plan["content"]


def test_a_proposal_with_bad_checks_is_refused():
    assert checked("Ship", "", [{**TESTED, "checks": "npm test"}])[1] == "the checks of phase 1 must be a list of at most 8 commands"
    assert checked("Ship", "", [{**TESTED, "checks": ["x"] * 9}])[1] == "the checks of phase 1 must be a list of at most 8 commands"
    assert checked("Ship", "", [{**TESTED, "checks": [" npm test ", ""], "look": 1}])[0]["phases"][0] == {**TESTED, "checks": ["npm test"], "look": True, "review": False, "handover_command": None, "handover_port": None}


def test_the_plan_is_kept_in_the_panel_by_the_tool_and_ticked_as_phases_close(session):
    engine = session.get_bind()
    agent = uuid.uuid4()
    session.add(Agent(id=agent, name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="x"))
    session.commit()
    run, _ = checking({}, phases=[{**TESTED, "gate": "none", "look": False}, {**REPORT, "gate": "none"}])
    run.on_change = lambda: side_panel.keep_plan(engine, agent, run.plan())
    run.on_change()

    first = side_panel.docs(session, agent)[0]

    assert (first["title"], first["kind"], first["held"], [item["done"] for item in first["items"]]) == ("Plan: Ship", "checklist", True, [False, False])

    asyncio.run(run.complete("Build", "Built it."))
    session.expire_all()
    after = side_panel.docs(session, agent)

    assert len(after) == 1 and [item["done"] for item in after[0]["items"]] == [True, False] and "### 1. Build (done)" in after[0]["content"]

    asyncio.run(run.reopen("Build", "The build was wrong."))
    session.expire_all()

    assert [item["done"] for item in side_panel.docs(session, agent)[0]["items"]] == [False, False] and "reopened 1 time(s)" in side_panel.docs(session, agent)[0]["content"]

    write, _ = side_panel.tools(engine, agent)

    with pytest.raises(ValueError, match='"Plan: Ship" is kept by the tool itself'):
        write.function("Plan: Ship", "I have decided we are finished.", [])

    held = session.query(side_panel.PanelDoc).one()

    with pytest.raises(ValueError, match="Its lines are ticked by the work itself"):
        side_panel.tick(session, held, 1, True)
