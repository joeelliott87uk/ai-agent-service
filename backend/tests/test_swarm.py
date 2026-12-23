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


def recruit(role="test writer", task="Write tests for app/cart.py.", model="", call_id="1", reasoning="", background=False):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name=TOOL_NAME, arguments={"role": role, "task": task, "model": model, "reasoning": reasoning, "background": background})], usage=dict(USAGE))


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


def test_a_helper_and_the_lead_changing_the_same_file_both_keep_their_work(shop):
    fleet = Fleet()
    (shop / "app" / "cart.py").write_text("def total():\n    return 0\n\n\ndef count():\n    return 0\n", encoding="utf-8")

    class Slow(FakeProvider):
        async def complete(self, messages, tools, system=None):
            if len(self.calls) == 1:  # the lead edits the same two files while the helper works
                (shop / "app" / "cart.py").write_text("def total():\n    return 0\n\n\ndef count():\n    return 2\n", encoding="utf-8")
                (shop / "app" / "colour.py").write_text("colour = 'teal'\n", encoding="utf-8")

            return await super().complete(messages, tools, system)

    fleet.providers[MODEL] = Slow([
        put("app/cart.py", "def total():\n    return 9\n\n\ndef count():\n    return 0\n"), put("app/colour.py", "colour = 'navy'\n", "2"), put("app/new.py", "x = 1\n", "3"), say("Fixed."),
    ])
    helpers = crew(shop, fleet)

    report = asyncio.run(helpers.recruit("fixer", "Fix total().", ""))

    assert "It changed app/cart.py, app/new.py, now in your workspace." in report
    assert "Somebody else had changed app/cart.py meanwhile: both sets of changes are in the file now" in report
    assert "changed the same lines of app/colour.py (its version is saved as app/colour.py.mackenzie-s-fixer-version)" in report
    assert (shop / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 9\n\n\ndef count():\n    return 2\n"  # the helper's fix and the lead's, in one file
    assert (shop / "app" / "colour.py").read_text(encoding="utf-8") == "colour = 'teal'\n"
    assert (shop / "app" / "colour.py.mackenzie-s-fixer-version").read_text(encoding="utf-8") == "colour = 'navy'\n"  # nothing the helper wrote is gone
    assert helpers.board[0]["files"] == ["app/cart.py", "app/new.py"] and not list((shop.parent / ".team").iterdir())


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


# --- two people changing the same file are merged without loss ---

from app.runtime import copies as working_copies  # noqa: E402


def both_change(tmp_path, original, mine, theirs, name="app.py"):
    workspace, copy = tmp_path / "site", tmp_path / "copy"
    workspace.mkdir()
    (workspace / name).write_text(original, encoding="utf-8")
    before = working_copies.make(workspace, copy, keep_base=True)
    (workspace / name).write_text(mine, encoding="utf-8")
    (copy / name).write_text(theirs, encoding="utf-8")

    return workspace, working_copies.merge_both(workspace, copy, before, "MacKenzie's test writer")


def test_changes_to_different_parts_of_one_file_are_put_together(tmp_path):
    original = "import os\n\ndef price():\n    return 1\n\ndef name():\n    return 'a'\n"
    mine = original.replace("return 1", "return 2")
    theirs = original.replace("return 'a'", "return 'b'") + "\ndef added():\n    return True\n"
    workspace, (brought, combined, beside) = both_change(tmp_path, original, mine, theirs)

    assert (brought, combined, beside) == ([], ["app.py"], [])
    assert (workspace / "app.py").read_text(encoding="utf-8") == "import os\n\ndef price():\n    return 2\n\ndef name():\n    return 'b'\n\ndef added():\n    return True\n"


def test_changes_to_the_same_lines_lose_neither_version(tmp_path):
    workspace, (brought, combined, beside) = both_change(tmp_path, "colour = 'red'\n", "colour = 'teal'\n", "colour = 'navy'\n")

    assert (brought, combined, beside) == ([], [], [("app.py", "app.py.mackenzie-s-test-writer-version")])
    assert (workspace / "app.py").read_text(encoding="utf-8") == "colour = 'teal'\n"  # the workspace keeps its own
    assert (workspace / "app.py.mackenzie-s-test-writer-version").read_text(encoding="utf-8") == "colour = 'navy'\n"  # and the other is there to fold in


def test_a_merge_takes_what_only_one_side_touched_and_keeps_work_over_a_removal(tmp_path):
    workspace, copy = tmp_path / "site", tmp_path / "copy"
    workspace.mkdir()

    for name in ("a.txt", "b.txt", "c.txt", "d.txt", "logo.bin"):
        (workspace / name).write_bytes(b"\xff\xfe one\n" if name == "logo.bin" else b"one\n")

    before = working_copies.make(workspace, copy, keep_base=True)
    (copy / "a.txt").write_text("theirs\n")  # only the copy changed it
    (copy / "new.txt").write_text("made\n")
    (copy / "b.txt").unlink()  # removed in the copy, untouched here
    (copy / "c.txt").unlink()  # removed in the copy, changed here
    (workspace / "c.txt").write_text("mine\n")
    (workspace / "d.txt").unlink()  # removed here, changed in the copy
    (copy / "d.txt").write_text("theirs\n")
    (workspace / "logo.bin").write_bytes(b"\xff\xfe mine\n")  # not text, changed by both
    (copy / "logo.bin").write_bytes(b"\xff\xfe theirs\n")
    brought, combined, beside = working_copies.merge_both(workspace, copy, before, "painter")

    assert (brought, combined, beside) == (["a.txt", "b.txt", "d.txt", "new.txt"], [], [("logo.bin", "logo.bin.painter-version")])
    assert (workspace / "a.txt").read_text() == "theirs\n" and (workspace / "new.txt").read_text() == "made\n" and not (workspace / "b.txt").exists()
    assert (workspace / "c.txt").read_text() == "mine\n" and (workspace / "d.txt").read_text() == "theirs\n"

    working_copies.discard(copy)

    assert not copy.exists() and not working_copies.base_of(copy).exists()


@pytest.mark.parametrize("base, ours, theirs, wanted", [
    ("a\nb\nc\n", "a\nb\nc\n", "a\nB\nc\n", "a\nB\nc\n"),
    ("a\nb\nc\n", "A\nb\nc\n", "a\nb\nC\n", "A\nb\nC\n"),
    ("a\nb\nc\n", "a\nc\n", "a\nb\nc\nd\n", "a\nc\nd\n"),
    ("", "x\n", "x\n", "x\n"),
    ("a\n", "b\n", "c\n", None),
    ("", "x\n", "y\n", None),
])
def test_lines_are_merged_only_where_the_two_sides_do_not_clash(base, ours, theirs, wanted):
    merged = working_copies.merged_lines(base.splitlines(True), ours.splitlines(True), theirs.splitlines(True))

    assert (None if merged is None else "".join(merged)) == wanted


# --- helpers that can be seen, that work while the lead works, and that can be given more to think with ---

from app.runtime import reasoning as thinking  # noqa: E402
from app.runtime.runs import Run  # noqa: E402
from app.runtime.swarm import REPORTS_TOOL  # noqa: E402


def collect(wait=True, call_id="r"):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name=REPORTS_TOOL, arguments={"wait": wait})], usage=dict(USAGE))


def test_the_board_shows_each_helpers_role_task_and_state_and_its_steps_carry_its_name(shop):
    fleet = Fleet()
    feed = Run()
    kept = []
    during = []

    class Watched(FakeProvider):
        async def complete(self, messages, tools, system=None):
            during.append([(line["name"], line["state"], line["steps"], line["doing"], line["detail"]) for line in helpers.state()])

            return await super().complete(messages, tools, system)

    fleet.providers[MODEL] = Watched([put("app/test_cart.py", "assert True\n"), say("Wrote one test. The discount path is still untested.")])
    helpers = Swarm(
        {**DEFAULTS, "confirm": False}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], shop, True, Budget(MODEL),
        get_provider=fleet.get, progress=feed.record, on_report=kept.append,
    )
    lead = FakeProvider([recruit(task="Write tests for the cart."), say("Done.")])
    feed.helpers = helpers

    run(lead, helpers, progress=feed.record)

    assert during == [[("MacKenzie's test writer", "working", 0, None, None)], [("MacKenzie's test writer", "working", 1, None, None)]]

    line = helpers.state()[0]

    assert (line["name"], line["role"], line["task"], line["model"], line["state"], line["steps"], line["files"]) == ("MacKenzie's test writer", "test writer", "Write tests for the cart.", MODEL, "finished", 1, ["app/test_cart.py"])
    assert line["report"].endswith("Wrote one test. The discount path is still untested.") and line["dollars"] > 0 and line["seconds"] >= 0
    assert [(item["tool"], item.get("worker"), item["status"]) for item in feed.events if item["kind"] == "tool"] == [("recruit_helper", None, "ok"), ("write_file", "MacKenzie's test writer", "ok")]
    assert feed.snapshot()["helpers"][0]["state"] == "finished"
    assert kept[0]["name"] == "MacKenzie's test writer" and kept[0]["report"] == line["report"]  # the whole report, handed over to be kept


def test_two_helpers_in_the_same_role_are_told_apart(shop):
    fleet = Fleet()
    fleet.providers[MODEL] = FakeProvider([say("One."), say("Two.")])
    helpers = crew(shop, fleet)

    asyncio.run(helpers.recruit("writer", "Write a.", ""))
    asyncio.run(helpers.recruit("writer", "Write b.", ""))

    assert [line["name"] for line in helpers.board] == ["MacKenzie's writer", "MacKenzie's writer 2"]


def test_the_lead_keeps_working_while_a_helper_works_and_reads_its_report_later(shop):
    fleet = Fleet()
    release = asyncio.Event()
    order = []

    class Held(FakeProvider):
        async def complete(self, messages, tools, system=None):
            if not self.calls:
                await release.wait()  # the helper is still working until the lead has done its own part

            order.append("helper")

            return await super().complete(messages, tools, system)

    class Lead(FakeProvider):
        async def complete(self, messages, tools, system=None):
            reply = await super().complete(messages, tools, system)
            order.append("lead")

            if len(self.calls) == 2:
                release.set()

            return reply

    fleet.providers[MODEL] = Held([put("app/test_cart.py", "assert True\n"), say("Tests written.")])
    lead = Lead([recruit(background=True), put("app/own.py", "mine = 1\n", "o"), collect(), say("Shipped.")])
    helpers = crew(shop, fleet)

    result = run(lead, helpers, workspace=shop, trusted=True)

    assert order[:2] == ["lead", "lead"] and "helper" in order[2:]  # the lead recruited and wrote its own file before the helper moved at all
    assert result.steps[0]["result"].startswith("MacKenzie's test writer has started and works while you carry on.")
    assert result.steps[2]["result"].startswith("[MacKenzie's test writer]\nHelper (test writer") and result.steps[2]["result"].endswith("Tests written.")
    assert (shop / "app" / "own.py").exists() and (shop / "app" / "test_cart.py").exists() and result.text == "Shipped."
    assert helpers.running == {} and helpers.board[0]["background"] is True


def test_a_lead_that_answers_before_its_helpers_finish_is_given_their_reports_first(shop):
    fleet = Fleet()
    fleet.providers[MODEL] = FakeProvider([put("app/test_cart.py", "assert True\n"), say("Tests written, one fails.")])
    lead = FakeProvider([recruit(background=True), say("All done."), say("All done, and the helper found a failing test.")])
    helpers = crew(shop, fleet)

    result = run(lead, helpers, workspace=shop)

    assert result.text == "All done, and the helper found a failing test."
    assert "[Helpers] You answered before reading these helpers' reports." in lead.calls[2][-1]["content"] and "Tests written, one fails." in lead.calls[2][-1]["content"]
    assert (shop / "app" / "test_cart.py").exists() and helpers.running == {}


def test_looking_without_waiting_says_who_is_still_working(shop):
    fleet = Fleet()
    release = asyncio.Event()

    class Held(FakeProvider):
        async def complete(self, messages, tools, system=None):
            await release.wait()

            return await super().complete(messages, tools, system)

    fleet.providers[MODEL] = Held([say("Late.")])
    helpers = crew(shop, fleet)

    async def work():
        await helpers.recruit("slow one", "Take your time.", "", "", True)
        early = await helpers.reports(wait=False)
        release.set()

        return early, await helpers.reports(wait=True), await helpers.reports(wait=False)

    early, late, after = asyncio.run(work())

    assert early == "No helper has finished since you last looked.\n\nStill working: MacKenzie's slow one."
    assert late.startswith("[MacKenzie's slow one]") and late.endswith("Late.") and after == "No helper has finished since you last looked."


def test_a_helper_left_working_when_the_lead_is_gone_is_ended(shop):
    fleet = Fleet()

    class Stuck(FakeProvider):
        async def complete(self, messages, tools, system=None):
            await asyncio.Event().wait()

    fleet.providers[MODEL] = Stuck([])
    helpers = crew(shop, fleet)

    async def work():
        await helpers.recruit("stuck one", "Never finish.", "", "", True)
        await helpers.close(patience=0.05)

        return list(helpers.running.values())[0]

    task = asyncio.run(work())

    assert task.cancelled() and helpers.board[0]["state"] == "stopped" and not list((shop.parent / ".team").iterdir())


def test_a_helper_can_be_given_a_stronger_model_and_a_higher_reasoning_setting(shop):
    fleet = Fleet()
    levels = []

    class Thinking(FakeProvider):
        async def complete(self, messages, tools, system=None):
            levels.append(thinking.chosen.get())

            return await super().complete(messages, tools, system)

    fleet.providers["gpt-6.2-sol-pro"] = Thinking([say("Designed.")])
    helpers = crew(shop, fleet)

    async def work():
        thinking.chosen.set("low")  # the lead's own setting

        return await helpers.recruit("architect", "Design the checkout.", "gpt-6.2-sol-pro", "high"), thinking.chosen.get()

    report, lead_level = asyncio.run(work())

    assert levels == ["high"] and lead_level == "low"  # the helper thought harder, and the lead's setting was left as it was
    assert report.startswith("Helper (architect, gpt-6.2-sol-pro, reasoning high) finished")
    assert (helpers.board[0]["model"], helpers.board[0]["reasoning"]) == ("gpt-6.2-sol-pro", "high")

    schema = helpers.tool().parameters

    assert schema["properties"]["reasoning"]["enum"] == ["", "low", "medium", "high"] and schema["required"] == ["role", "task", "model", "reasoning", "background"]
    assert "a stronger one for a part that is hard" in schema["properties"]["model"]["description"]


def test_a_wrong_model_name_is_answered_with_the_models_there_are(shop):
    class Listed:
        def __init__(self, id):
            self.id = id

    async def models(kind):
        return [Listed("gpt-6.2-sol"), Listed("gemini-4-neon")]

    helpers = Swarm({**DEFAULTS, "confirm": False}, run_agent, "MacKenzie", MODEL, ["read_file"], shop, True, Budget(MODEL), get_provider=Fleet().get, models=models)

    said = asyncio.run(helpers.recruit("architect", "Design it.", "gpt-9"))

    assert said == "Error: Unknown model: gpt-9. Leave model empty to give the helper your own model. Models there are: gpt-6.2-sol, gemini-4-neon." and helpers.spawned == [0] and helpers.board == []


def test_an_agent_is_told_to_do_one_line_of_work_itself_and_recruit_only_for_parts_that_run_alongside(shop):
    said = crew(shop, Fleet()).tool().description

    assert "A helper costs more than doing the work yourself" in said
    assert "never hand a helper the whole task or the part you would otherwise be doing" in said
    assert "Recruit only when you will be working on another part meanwhile: set background to true" in said
