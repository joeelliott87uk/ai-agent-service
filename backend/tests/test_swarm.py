import asyncio

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import User
from app.providers.fake_provider import FakeProvider
from app.runtime import pricing, swarm
from app.runtime.agents import run_agent
from app.runtime.pricing import Budget, charge, current_budget
from app.runtime.swarm import DEFAULTS, TOOL_NAME, Swarm
from app.runtime.types import ModelReply, ToolCall
from app.runtime.workflows import WorkflowRun
from main import app

MODEL = "gpt-6.2-sol"
USAGE = {"input": 1000, "cached": 0, "output": 100}
SPENT = pricing.cost_of(pricing.price_for(MODEL), USAGE)
WORKFLOW = {"name": "Ship it", "scope": "Only files under app/.", "max_changed_lines": 200, "phases": [
    {"name": "Build", "instructions": "Build the feature.", "gate": "none", "command": None},
    {"name": "Report", "instructions": "Report.", "gate": "none", "command": None},
]}


def recruit(role="test writer", task="Write tests for app/cart.py.", model="", call_id="1"):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name=TOOL_NAME, arguments={"role": role, "task": task, "model": model})], usage=dict(USAGE))


def say(text):
    return ModelReply(message=text, usage=dict(USAGE))


class Fleet:
    """Hands out a scripted provider per model, and remembers each one so a test can see what a helper was told."""

    def __init__(self):
        self.providers = {}

    async def get(self, model_id):
        if model_id not in self.providers:
            raise ValueError(f"Unknown model: {model_id}")

        return self.providers[model_id]


def make(fleet, budget=None, workflow=None, approve=None, **settings):
    return Swarm(
        {**DEFAULTS, "confirm": False, **settings}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], None, True,
        budget or Budget(MODEL), workflow=workflow, approve=approve, get_provider=fleet.get,
    )


def run(lead, helpers, budget=None, **options):
    budget = budget or helpers.budget

    async def work():
        current_budget.set(budget)

        return await run_agent("Ship the cart feature.", provider=lead, system="Be precise.", allowed_tools=["read_file", "write_file"], budget=budget, swarm=helpers, **options)

    return asyncio.run(work())


def test_an_agent_recruits_a_helper_and_gets_its_report_back():
    fleet = Fleet()
    fleet.providers = {MODEL: FakeProvider([say("Wrote 4 tests in tests/test_cart.py. All pass.")])}
    lead = FakeProvider([recruit(), say("Shipped, with tests.")])
    helpers = make(fleet)

    result = run(lead, helpers)

    report = result.steps[0]["result"]
    assert result.text == "Shipped, with tests." and helpers.spawned == [1]
    assert report.startswith(f"Helper (test writer, {MODEL}) finished after 0 steps, costing $") and report.endswith("Wrote 4 tests in tests/test_cart.py. All pass.")
    assert TOOL_NAME in lead.tool_names[0] and lead.tool_names[0][:2] == ["read_file", "write_file"]

    helper = fleet.providers[MODEL]
    assert helper.calls[0] == [{"role": "user", "content": "Write tests for app/cart.py."}]  # the helper sees its task, not the lead's chat
    assert helper.systems[0].startswith("You are a helper agent recruited by MacKenzie for one part of a larger job. Your role: test writer.")
    assert TOOL_NAME not in helper.tool_names[0]  # at depth 1 a helper cannot recruit


def test_what_a_helper_spends_is_on_the_jobs_bill():
    fleet = Fleet()
    fleet.providers = {MODEL: FakeProvider([say("Done.")])}
    budget = Budget(MODEL)

    run(FakeProvider([recruit(), say("ok")]), make(fleet, budget), budget)

    assert budget.extras == {"helpers": pytest.approx(SPENT)} and budget.spent == pytest.approx(3 * SPENT)  # two lead requests and the helper's one


def test_a_helper_can_be_given_another_model():
    fleet = Fleet()
    fleet.providers = {MODEL: FakeProvider([]), "cheap-model": FakeProvider([say("Done cheaply.")])}
    lead = FakeProvider([recruit(model="cheap-model"), say("ok")])

    result = run(lead, make(fleet))

    assert "Helper (test writer, cheap-model) finished" in result.steps[0]["result"] and len(fleet.providers["cheap-model"].calls) == 1


def test_an_unknown_model_is_refused_without_using_up_a_helper():
    fleet = Fleet()
    helpers = make(fleet)

    result = run(FakeProvider([recruit(model="made-up"), say("ok")]), helpers)

    assert result.steps[0]["result"] == "Error: Unknown model: made-up. Leave model empty to give the helper your own model."
    assert helpers.spawned == [0]


def test_a_job_cannot_recruit_more_helpers_than_its_limit():
    fleet = Fleet()
    fleet.providers = {MODEL: FakeProvider([say("One."), say("Two.")])}
    lead = FakeProvider([recruit(call_id="1"), recruit(task="Another part.", call_id="2"), recruit(task="A third part.", call_id="3"), say("ok")])
    helpers = make(fleet, max_helpers=2)

    result = run(lead, helpers)

    assert helpers.spawned == [2] and len(fleet.providers[MODEL].calls) == 2
    assert result.steps[2]["result"] == "Error: this job has already recruited its 2 helpers, which is the most allowed. Do the rest yourself."


def test_a_helper_never_gets_more_money_than_its_cap_or_than_the_job_has_left():
    fleet = Fleet()
    seen = []

    async def spy(task, **options):
        seen.append(options["budget"].limit)

        return await run_agent(task, **options)

    fleet.providers = {MODEL: FakeProvider([say("a"), say("b")])}
    budget = Budget(MODEL, limit=1.0)
    helpers = make(fleet, budget, helper_budget_dollars=0.3)
    helpers.run_agent = spy

    assert asyncio.run(helpers.recruit("r", "t", "")).startswith("Helper (r")

    budget.spent = 0.9

    asyncio.run(helpers.recruit("r", "t", ""))
    budget.spent = 1.0

    assert seen == [0.3, pytest.approx(0.1)]  # the cap first, then only what the job had left
    assert asyncio.run(helpers.recruit("r", "t", "")) == "Error: the job has no money left for a helper."


def test_the_owner_is_asked_before_a_helper_starts_when_the_setting_says_so():
    asked = []

    async def refuse(tool, arguments):
        asked.append((tool, arguments["role"]))

        return False

    fleet = Fleet()
    fleet.providers = {MODEL: FakeProvider([])}
    helpers = make(fleet, confirm=True)

    result = run(FakeProvider([recruit(), say("I will do it myself.")]), helpers, approve=refuse)

    assert asked == [(TOOL_NAME, "test writer")] and "did not approve" in result.steps[0]["result"]
    assert helpers.spawned == [0] and fleet.providers[MODEL].calls == []
    assert not make(fleet).needs_approval({}) and make(fleet, confirm=True).needs_approval({})


def test_a_helper_inherits_the_scope_the_limit_and_the_phase_in_hand():
    fleet = Fleet()
    fleet.providers = {MODEL: FakeProvider([say("Done.")])}
    workflow = WorkflowRun(WORKFLOW, 0, None, None)
    helpers = make(fleet, workflow=workflow)

    asyncio.run(helpers.recruit("builder", "Build the cart.", ""))
    told = fleet.providers[MODEL].systems[0]

    assert "Scope of the job, which you must stay inside: Only files under app/." in told
    assert "at most 200 lines in total" in told
    assert "you are helping with this phase only" in told and "[Workflow phase 1 of 2: Build]\nBuild the feature." in told
    assert "complete_phase" not in fleet.providers[MODEL].tool_names[0]  # only the lead moves the workflow on
    assert "Report." not in told  # a later phase's instructions are not handed out early


def test_helpers_may_recruit_helpers_only_as_deep_as_the_setting_allows():
    fleet = Fleet()
    # One scripted model answers in turn: the helper recruits, its sub-helper answers, then the helper finishes
    fleet.providers = {MODEL: FakeProvider([recruit(role="sub-helper", task="A part of my part."), say("Sub-helper done."), say("Helper done.")])}
    helpers = make(fleet, max_depth=2, max_helpers=5)

    report = asyncio.run(helpers.recruit("builder", "Build it.", ""))
    offered = fleet.providers[MODEL].tool_names

    assert report.endswith("Helper done.") and helpers.spawned == [2]
    assert TOOL_NAME in offered[0] and TOOL_NAME not in offered[1]  # depth 1 may recruit, depth 2 may not


def test_recruiting_can_be_switched_off_and_is_never_offered_to_an_agent_with_no_tools():
    fleet = Fleet()
    lead = FakeProvider([say("ok")])

    run(lead, make(fleet, enabled=False))

    assert TOOL_NAME not in lead.tool_names[0] and not make(fleet, max_helpers=0).may_recruit

    bare = FakeProvider([say("ok")])
    asyncio.run(run_agent("hi", provider=bare, allowed_tools=[], swarm=make(fleet)))

    assert bare.tool_names == [[]]


def test_a_helper_that_crashes_is_reported_and_what_it_spent_still_counts():
    async def broken(task, **options):
        charge("image", "an-image-model-nobody-has-priced")

        raise RuntimeError("the model went away")

    fleet = Fleet()
    fleet.providers = {MODEL: FakeProvider([])}
    budget = Budget(MODEL)
    helpers = make(fleet, budget)
    helpers.run_agent = broken

    assert asyncio.run(helpers.recruit("r", "t", "")) == "Error: the helper (r) failed: the model went away"
    assert budget.extras == {"helpers": pricing.TOOL_PRICES["image"]} and current_budget.get() is None


# The settings.

@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


def test_swarm_settings_start_at_the_defaults_and_can_be_changed(client, session):
    assert client.get("/settings/swarm").json() == DEFAULTS

    changed = client.put("/settings/swarm", json={"max_helpers": 6, "confirm": False, "helper_budget_dollars": 0.5}).json()

    assert changed == {**DEFAULTS, "max_helpers": 6, "confirm": False, "helper_budget_dollars": 0.5}
    assert client.get("/settings/swarm").json() == changed and swarm.load(session, None) == changed


@pytest.mark.parametrize("bad", [{"max_helpers": 21}, {"max_helpers": -1}, {"max_depth": 0}, {"max_depth": 4}, {"helper_budget_dollars": 0}, {"helper_steps": 0}, {"builders_at_once": 0}, {"builders_at_once": 11}, {"surprise": True}])
def test_swarm_settings_that_make_no_sense_are_refused(client, bad):
    assert client.put("/settings/swarm", json=bad).status_code == 422


def test_with_sign_in_on_each_user_has_their_own_swarm_settings(client, session, monkeypatch):
    from app.auth.sessions import COOKIE, start_session

    monkeypatch.setenv("AUTH", "on")
    joe, sam = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([joe, sam])
    session.commit()

    def as_user(user):
        made = TestClient(app)
        made.cookies.set(COOKIE, start_session(session, user))

        return made

    as_user(joe).put("/settings/swarm", json={"enabled": False})

    assert as_user(joe).get("/settings/swarm").json()["enabled"] is False
    assert as_user(sam).get("/settings/swarm").json() == DEFAULTS
    assert swarm.load(session, joe.id)["enabled"] is False and swarm.load(session, sam.id)["enabled"] is True
    assert TestClient(app).get("/settings/swarm").status_code == 401


# A helper's own workspace.

def put(path, content, call_id="w"):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name="write_file", arguments={"path": path, "content": content, "overwrite": True})], usage=dict(USAGE))


@pytest.fixture
def shop(tmp_path):
    folder = tmp_path / "agents" / "shop"
    (folder / "app").mkdir(parents=True)
    (folder / "app" / "cart.py").write_text("def total():\n    return 0\n", encoding="utf-8")

    return folder


def crew(shop, fleet, snapshots=None, **settings):
    return Swarm(
        {**DEFAULTS, "confirm": False, **settings}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], shop, True, Budget(MODEL),
        snapshots=snapshots, get_provider=fleet.get,
    )


def test_a_helper_works_in_its_own_copy_and_its_changes_are_brought_back(shop):
    fleet = Fleet()
    seen = []

    class Watching(FakeProvider):
        async def complete(self, messages, tools, system=None):
            seen.append((shop / "app" / "test_cart.py").exists())  # is the real workspace touched while the helper works?

            return await super().complete(messages, tools, system)

    fleet.providers[MODEL] = Watching([put("app/test_cart.py", "assert True\n"), say("Tests written.")])
    helpers = crew(shop, fleet)

    report = asyncio.run(helpers.recruit("test writer", "Write tests.", ""))

    assert seen == [False, False]  # not until it has finished
    assert "It changed app/test_cart.py, now in your workspace." in report and report.endswith("Tests written.")
    assert (shop / "app" / "test_cart.py").read_text(encoding="utf-8") == "assert True\n"
    assert "in your own copy of the project" in fleet.providers[MODEL].systems[0]
    assert not list((shop.parent / ".team").iterdir())  # the copy is gone


def test_a_helper_that_changes_nothing_says_so(shop):
    fleet = Fleet()
    fleet.providers[MODEL] = FakeProvider([say("The code looks right.")])

    assert "It changed no files." in asyncio.run(crew(shop, fleet).recruit("reviewer", "Review app/cart.py.", ""))


def test_helpers_recruited_together_work_at_the_same_time(shop):
    fleet = Fleet()
    together = asyncio.Event()
    inside = []

    class Meeting(FakeProvider):
        async def complete(self, messages, tools, system=None):
            if not self.calls:
                inside.append(1)

                if len(inside) == 2:
                    together.set()

                await asyncio.wait_for(together.wait(), 2)  # helpers working one after another would wait here for ever

            return await super().complete(messages, tools, system)

    fleet.providers["a"] = Meeting([put("app/a.py", "A = 1\n"), say("A done.")])
    fleet.providers["b"] = Meeting([put("app/b.py", "B = 2\n"), say("B done.")])
    helpers = crew(shop, fleet)

    async def work():
        return await asyncio.gather(helpers.recruit("a writer", "Write a.", "a"), helpers.recruit("b writer", "Write b.", "b"))

    first, second = asyncio.run(work())

    assert "It changed app/a.py" in first and "It changed app/b.py" in second
    assert (shop / "app" / "a.py").is_file() and (shop / "app" / "b.py").is_file() and helpers.tool().parallel


def test_a_helpers_changes_never_overwrite_a_file_changed_meanwhile(shop):
    fleet = Fleet()

    class Slow(FakeProvider):
        async def complete(self, messages, tools, system=None):
            if len(self.calls) == 1:
                (shop / "app" / "cart.py").write_text("the lead's own fix\n", encoding="utf-8")  # the lead edits the same file while the helper works

            return await super().complete(messages, tools, system)

    fleet.providers[MODEL] = Slow([put("app/cart.py", "the helper's fix\n"), put("app/new.py", "x = 1\n", "2"), say("Fixed.")])

    report = asyncio.run(crew(shop, fleet).recruit("fixer", "Fix total().", ""))

    assert "Its changes were NOT brought into your workspace, because these files were changed by someone else while the helper was working (app/cart.py)" in report
    assert (shop / "app" / "cart.py").read_text(encoding="utf-8") == "the lead's own fix\n" and not (shop / "app" / "new.py").exists()  # all or nothing


def test_the_owner_can_have_helpers_share_the_workspace_instead(shop):
    fleet = Fleet()
    fleet.providers[MODEL] = FakeProvider([put("app/test_cart.py", "assert True\n"), say("Tests written.")])
    helpers = crew(shop, fleet, helper_own_workspace=False)

    report = asyncio.run(helpers.recruit("test writer", "Write tests.", ""))

    assert (shop / "app" / "test_cart.py").is_file() and "now in your workspace" not in report and not (shop.parent / ".team").exists()
    assert "in the shared workspace" in fleet.providers[MODEL].systems[0] and not helpers.tool().parallel
    assert "works in your workspace" in helpers.tool().description


def test_a_snapshot_is_taken_before_a_helpers_work_is_brought_in(shop):
    fleet = Fleet()
    fleet.providers[MODEL] = FakeProvider([put("app/cart.py", "def total():\n    return 42\n"), say("Fixed.")])
    taken = []

    class Recorder:
        def take(self, label, seq=None):
            taken.append((label, (shop / "app" / "cart.py").read_text(encoding="utf-8")))

    asyncio.run(crew(shop, fleet, snapshots=Recorder()).recruit("fixer", "Fix total().", ""))

    assert taken == [("bringing in the fixer's work", "def total():\n    return 0\n")]  # the files as they were, so the change can be taken back


def test_helpers_recruited_in_the_same_moment_cannot_go_over_the_limit(shop):
    fleet = Fleet()
    fleet.providers[MODEL] = FakeProvider([say("one"), say("two")])
    helpers = crew(shop, fleet, max_helpers=1)

    async def work():
        return await asyncio.gather(helpers.recruit("a", "t", ""), helpers.recruit("b", "t", ""))

    answers = asyncio.run(work())

    assert sum("already recruited its 1 helper" in answer for answer in answers) == 1 and helpers.spawned == [1]
