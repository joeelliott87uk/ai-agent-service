import asyncio
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from app.api.run_service import team_board
from app.persistence.database import get_session
from app.persistence.models import Agent, RunRecord
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import checkpoints, pricing
from app.runtime.agents import run_agent
from app.runtime.pricing import Budget, current_budget
from app.runtime.snapshots import Snapshots
from app.runtime.swarm import DEFAULTS
from app.runtime.team import ASSIGN_TOOL, BOARD_TOOL, Team, claimed, hashes, overlap, sweep, unfinished_copies, verdict_of
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from app.runtime.workflows import WorkflowRun
from main import app

MODEL = "gpt-6.2-sol"
USAGE = {"input": 1000, "cached": 0, "output": 100}
SPENT = pricing.cost_of(pricing.price_for(MODEL), USAGE)
PASS, FAIL = "Looks right.\nVERDICT: PASS", "The total is wrong.\nVERDICT: FAIL: cart.total() ignores quantity"


def write(path, content, call_id="1"):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name="write_file", arguments={"path": path, "content": content, "overwrite": True})], usage=dict(USAGE))


def say(text):
    return ModelReply(message=text, usage=dict(USAGE))


@pytest.fixture
def workspace(tmp_path):
    folder = tmp_path / "agents" / "mackenzie"
    (folder / "app").mkdir(parents=True)
    (folder / "app" / "cart.py").write_text("def total():\n    return 0\n", encoding="utf-8")
    (folder / "README.md").write_text("# shop\n", encoding="utf-8")
    (folder / "node_modules").mkdir()
    (folder / "node_modules" / "big.js").write_text("x", encoding="utf-8")

    return folder


def make(workspace, replies, budget=None, saved=None, board=None, workflow=None, run_command=None, **settings):
    provider = FakeProvider(replies)

    async def get_provider(model_id):
        if model_id not in (MODEL, "cheap-model"):
            raise ValueError(f"Unknown model: {model_id}")

        return provider

    async def no_command(command, workspace=None, timeout=None, dev=False):
        return "Exit code 0.\nok"

    team = Team(
        {**DEFAULTS, "confirm": False, **settings}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], workspace, True,
        budget or Budget(MODEL), workflow=workflow, get_provider=get_provider, board=board,
        save=None if saved is None else lambda parts: saved.append([dict(part) for part in parts]), run_command=run_command or no_command,
    )
    team.provider = provider

    return team


def assign(team, name="cart", task="Make total() add up the cart.", files=("app/cart.py",), model="", check=""):
    return asyncio.run(team.assign(name, task, list(files), model, check))


# The small pieces.

def test_claims_cover_a_file_or_a_whole_folder():
    assert claimed("app/cart.py", ["app/cart.py"]) and claimed("app/cart/items.py", ["app/cart/"])
    assert not claimed("app/cart.py", ["app/cart/"]) and not claimed("app/other.py", ["app/cart.py"])
    assert overlap(["app/cart/items.py", "README.md"], ["app/cart/"]) == ["app/cart/items.py"]
    assert overlap(["app/"], ["app/cart.py"]) == ["app/"] and overlap(["a.py"], ["b.py"]) == []


def test_a_checker_must_say_pass_plainly():
    assert verdict_of(PASS) == (True, "")
    assert verdict_of(FAIL) == (False, "cart.total() ignores quantity")
    assert verdict_of("It is probably fine.") == (False, "the checker gave no verdict")
    assert verdict_of("VERDICT: FAIL: first\nfixed now\nVERDICT: PASS") == (True, "")  # the last word counts
    assert verdict_of(None)[0] is False


# One part, start to finish.

def test_a_part_is_built_in_a_copy_passed_by_the_checker_and_merged(workspace):
    saved = []
    team = make(workspace, [write("app/cart.py", "def total():\n    return 42\n"), say("total() now adds up the cart."), say(PASS)], saved=saved)

    report = assign(team)

    assert report.startswith("Part cart was built, passed by the checker and merged (app/cart.py), costing $")
    assert (workspace / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 42\n"
    assert team.state() == [{"name": "cart", "status": "merged", "files": ["app/cart.py"], "model": MODEL, "note": "1 file merged", "dollars": round(3 * SPENT, 6)}]
    assert [board[0]["status"] for board in saved] == ["building", "building", "checking", "merged"]  # the board is saved as it changes
    assert not (workspace.parent / ".team").exists() or list((workspace.parent / ".team").iterdir()) == []  # the copy is cleaned up

    builder, checker = team.provider.systems[0], team.provider.systems[2]
    assert 'Your part of the job is called "cart"' in builder and "Only these are yours to change: app/cart.py" in builder
    assert "You are the checker" in checker and "Do not change any file" in checker
    assert "write_file" in team.provider.tool_names[0] and "write_file" not in team.provider.tool_names[2]  # the checker can only read


def test_what_the_team_spends_is_on_the_jobs_bill(workspace):
    budget = Budget(MODEL)
    team = make(workspace, [say("Nothing to do."), say(PASS)], budget)

    assign(team)

    assert budget.extras == {"team": pytest.approx(2 * SPENT)} and current_budget.get() is None


def test_a_part_the_checker_fails_gets_another_try_with_the_reason_and_then_merges(workspace):
    team = make(workspace, [
        write("app/cart.py", "def total():\n    return 1\n"), say("Done."), say(FAIL),
        write("app/cart.py", "def total():\n    return 42\n", "2"), say("Fixed."), say(PASS),
    ])

    report = assign(team)

    assert "passed by the checker and merged" in report and "return 42" in (workspace / "app" / "cart.py").read_text(encoding="utf-8")
    assert "The checker did not pass your last try. Fix this, then report again:\ncart.total() ignores quantity" in team.provider.calls[3][0]["content"]


def test_a_part_that_never_passes_is_not_merged(workspace):
    team = make(workspace, [write("app/cart.py", "broken"), say("Done."), say(FAIL), say("Still done."), say(FAIL)])

    report = assign(team)

    assert report.startswith("Part cart FAILED and nothing of it was merged. Not passed after 2 tries: cart.total() ignores quantity")
    assert (workspace / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 0\n"  # the real workspace is untouched
    assert team.state()[0]["status"] == "failed"


def test_a_failing_check_command_sends_the_builder_back_before_the_checker_is_asked(workspace):
    outcomes = iter(["Exit code 1.\nAssertionError: 0 != 42", "Exit code 0.\nok"])
    ran = []

    async def run_command(command, workspace=None, timeout=None, dev=False):
        ran.append((command, workspace.parent.name))

        return next(outcomes)

    team = make(workspace, [say("Done."), write("app/cart.py", "def total():\n    return 42\n"), say("Fixed."), say(PASS)], run_command=run_command)

    report = assign(team, check="python3 -m pytest")

    assert "merged" in report and ran == [("python3 -m pytest", ".team")] * 2  # the check runs in the builder's copy, never the real workspace
    assert "The check command failed.\n$ python3 -m pytest\nExit code 1.\nAssertionError: 0 != 42" in team.provider.calls[1][0]["content"]
    assert len(team.provider.calls) == 4  # the checker was only asked once the check passed


# Claims and collisions.

def test_a_change_outside_the_parts_claim_stops_the_merge(workspace):
    team = make(workspace, [write("app/cart.py", "ok"), write("README.md", "# hacked\n", "2"), say("Done."), say(PASS)])

    report = assign(team)

    assert report.startswith("Part cart is BLOCKED: it was passed by the checker but NOT merged, because it changed files outside its claim (README.md). Assign it again with the same name and those files added")
    assert (workspace / "README.md").read_text(encoding="utf-8") == "# shop\n" and "return 0" in (workspace / "app" / "cart.py").read_text(encoding="utf-8")
    assert team.state()[0]["status"] == "blocked" and team.saved(team.parts[0]) is not None  # nothing merged, and nothing thrown away either

    widened = asyncio.run(team.assign("cart", "Fix total().", ["app/cart.py", "README.md"], "", ""))  # the lead agrees the README is part of it

    assert "merged (README.md, app/cart.py)" in widened and (workspace / "README.md").read_text(encoding="utf-8") == "# hacked\n"
    assert team.state()[0]["status"] == "merged" and not list((workspace.parent / ".team").iterdir())


def test_a_file_someone_else_changed_meanwhile_is_never_overwritten(workspace):
    team = make(workspace, [write("app/cart.py", "builder's version"), say("Done."), say(PASS)])
    real = team.run_agent

    async def lead_edits_meanwhile(message, **options):
        result = await real(message, **options)

        if "builder" in options["system"]:
            (workspace / "app" / "cart.py").write_text("the lead's version", encoding="utf-8")

        return result

    team.run_agent = lead_edits_meanwhile

    report = assign(team)

    assert "NOT merged, because these files were changed by someone else while the part was being built (app/cart.py)" in report
    assert (workspace / "app" / "cart.py").read_text(encoding="utf-8") == "the lead's version"


def test_a_new_file_and_a_deleted_file_are_both_merged(workspace):
    team = make(workspace, [write("app/cart/items.py", "ITEMS = []\n"), say("Done."), say(PASS)])

    assert "merged (app/cart/items.py)" in assign(team, files=("app/cart/",))
    assert (workspace / "app" / "cart" / "items.py").read_text(encoding="utf-8") == "ITEMS = []\n"

    copy_before = hashes(workspace)
    gone = dict(copy_before)
    del gone["README.md"]
    part = {"name": "tidy", "files": ["README.md"]}
    other = workspace.parent / "copy"
    other.mkdir()
    (other / "app").mkdir()

    for path in gone:
        (other / path).parent.mkdir(parents=True, exist_ok=True)
        (other / path).write_bytes((workspace / path).read_bytes())

    assert team.merge(part, other, copy_before) == (["README.md"], None, []) and not (workspace / "README.md").exists()


def test_built_folders_are_left_out_of_the_copy_and_the_comparison(workspace):
    assert "node_modules/big.js" not in hashes(workspace) and set(hashes(workspace)) == {"README.md", "app/cart.py"}


def test_a_part_is_refused_when_it_makes_no_sense_or_breaks_a_limit(workspace):
    team = make(workspace, [say("Done."), say(PASS)], max_parts=1)

    assert assign(team, name=" ") == "Error: a part needs a name and at least one file or folder that is its to change."
    assert assign(team, files=()) == "Error: a part needs a name and at least one file or folder that is its to change."
    assert assign(team, model="made-up") == "Error: Unknown model: made-up. Leave model empty to give the builder your own model."
    assert team.parts == []

    assert "merged" in assign(team)
    assert assign(team) == "Error: there is already a part called cart."
    assert assign(team, name="docs", files=("README.md",)) == "Error: this job has used its 1 parts, which is the most allowed. Do the rest yourself."


def test_a_file_belongs_to_one_unfinished_part_at_a_time(workspace):
    board = [{"name": "api", "task": "t", "files": ["app/"], "model": MODEL, "status": "building", "note": "", "dollars": 0.0}]
    team = make(workspace, [], board=board)
    team.parts[0]["status"] = "building"  # as if another builder were at work on it now

    assert assign(team, name="cart") == "Error: app/cart.py is claimed by the part api, which is not finished. A file belongs to one part at a time."


def test_there_is_no_part_without_money_left(workspace):
    budget = Budget(MODEL, limit=1.0)
    budget.spent = 1.0

    assert assign(make(workspace, [], budget)) == "Error: the job has no money left for another part."


# The board, restarts and the plan.

def test_the_board_lists_every_part_and_survives_a_restart(workspace, session):
    agent = Agent(name="A", description="", gender="female", model_id=MODEL, voice_id=None, headshot="", system_prompt="x")
    session.add(agent)
    session.commit()
    record = RunRecord(agent_id=agent.id, goal="g", status="running")
    session.add(record)
    session.commit()
    board, save = team_board(session, record.id)
    team = make(workspace, [write("app/cart.py", "v2"), say("Done."), say(PASS)])
    team.save = save

    assert board == [] and team.board() == "The task board is empty: no part has been assigned yet."

    assign(team)

    assert team.board() == "- cart: merged (app/cart.py) - 1 file merged"

    saved, _ = team_board(session, record.id)
    saved.append({"name": "docs", "files": ["README.md"], "model": MODEL, "status": "building", "note": "", "dollars": 0.1})
    resumed = make(workspace, [], board=saved)

    assert [(part["name"], part["status"]) for part in resumed.parts] == [("cart", "merged"), ("docs", "interrupted")]
    assert "Nothing of it was merged" in resumed.parts[1]["note"]


def test_builders_and_checkers_inherit_the_scope_and_the_phase(workspace):
    workflow = WorkflowRun({"name": "Ship", "scope": "Only files under app/.", "max_changed_lines": 100, "phases": [
        {"name": "Build", "instructions": "Build the feature.", "gate": "none", "command": None}]}, 0, None, None)
    team = make(workspace, [say("Done."), say(PASS)], workflow=workflow)

    assign(team)

    for told in (team.provider.systems[0], team.provider.systems[1]):
        assert "Scope of the job, which you must stay inside: Only files under app/." in told and "at most 100 lines" in told
        assert "[Workflow phase 1 of 1: Build]" in told

    assert "complete_phase" not in team.provider.tool_names[0]


# The lead, through the real loop.

def test_a_lead_assigns_a_part_and_reads_the_board(workspace):
    builder_side = make(workspace, [write("app/cart.py", "def total():\n    return 42\n"), say("Done."), say(PASS)])
    lead = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name=ASSIGN_TOOL, arguments={"name": "cart", "task": "Fix total().", "files": ["app/cart.py"], "model": "", "check": ""})]),
        ModelReply(tool_calls=[ToolCall(id="2", name=BOARD_TOOL, arguments={})]),
        say("The cart part is merged."),
    ])

    result = asyncio.run(run_agent("Ship the cart.", provider=lead, allowed_tools=["read_file", "write_file"], workspace=workspace, trusted=True, team=builder_side))

    assert result.text == "The cart part is merged." and {ASSIGN_TOOL, BOARD_TOOL} <= set(lead.tool_names[0])
    assert "passed by the checker and merged" in result.steps[0]["result"] and result.steps[1]["result"] == "- cart: merged (app/cart.py) - 1 file merged"
    assert ASSIGN_TOOL not in builder_side.provider.tool_names[0]  # a builder does not lead a team of its own


def test_a_team_can_be_switched_off_and_needs_a_workspace(workspace):
    lead = FakeProvider([say("ok")])
    asyncio.run(run_agent("hi", provider=lead, allowed_tools=["read_file"], team=make(workspace, [], team_enabled=False)))

    assert ASSIGN_TOOL not in lead.tool_names[0] and not make(None, []).may_assign
    assert make(workspace, [], confirm=True).needs_approval({}) and not make(workspace, []).needs_approval({})


def test_only_an_autonomous_agent_is_offered_a_team(session, monkeypatch):
    fake = FakeProvider([say("ok"), say("ok")], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    try:
        for autonomous in (False, True):
            agent = Agent(name=f"A{autonomous}", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="x", autonomous=autonomous)
            session.add(agent)
            session.commit()
            reply = TestClient(app).post("/chat", json={"message": "hi", "agent_id": str(agent.id)}).json()

            assert reply["team"] == []

        assert ASSIGN_TOOL not in fake.tool_names[0] and ASSIGN_TOOL in fake.tool_names[1]
    finally:
        app.dependency_overrides.clear()
        registry.clear_cache()


def test_copies_left_by_a_run_that_was_cut_off_are_swept_away_at_startup(workspace):
    from app.runtime.team import sweep

    left = workspace.parent / ".team"
    (left / "mackenzie-1a2b" / "tiny").mkdir(parents=True)
    (left / "mackenzie-1a2b" / "tiny" / "calc.py").write_text("x", encoding="utf-8")
    (left / "mackenzie-3c4d").mkdir()

    assert sweep(workspace.parent) == 2 and list(left.iterdir()) == []
    assert sweep(workspace.parent) == 0 and sweep(workspace.parent / "nowhere") == 0
    assert (workspace / "app" / "cart.py").exists()  # the agents' own workspaces are never touched


# Builders at the same time.

class Meeting(FakeProvider):
    """A scripted model that counts how many of its kind are thinking at once, and can hold them until enough have arrived."""

    inside = 0
    peak = 0
    wait_for = 0
    full = None

    async def complete(self, messages, tools, system=None):
        cls = Meeting
        cls.inside += 1
        cls.peak = max(cls.peak, cls.inside)

        if cls.inside >= cls.wait_for and cls.full is not None:
            cls.full.set()

        try:
            if cls.wait_for and len(self.calls) == 0:
                await asyncio.wait_for(cls.full.wait(), 2)  # builders working one after another would wait here for ever

            await asyncio.sleep(0)

            return await super().complete(messages, tools, system)
        finally:
            cls.inside -= 1


def crew(workspace, scripts, wait_for=0, budget=None, saved=None, **settings):
    """A team whose builders each have their own scripted model, named after the part, so they can work at the same time."""
    Meeting.inside, Meeting.peak, Meeting.wait_for, Meeting.full = 0, 0, wait_for, None
    providers = {model: Meeting(replies) for model, replies in scripts.items()}

    async def get_provider(model_id):
        if model_id not in providers:
            raise ValueError(f"Unknown model: {model_id}")

        return providers[model_id]

    async def no_command(command, workspace=None, timeout=None, dev=False):
        return "Exit code 0.\nok"

    caps = []

    async def metered(message, **options):
        caps.append(options["budget"].limit)

        return await run_agent(message, **options)

    team = Team(
        {**DEFAULTS, "confirm": False, **settings}, metered, "MacKenzie", MODEL, ["read_file", "write_file"], workspace, True,
        budget or Budget(MODEL), get_provider=get_provider, run_command=no_command,
        save=None if saved is None else lambda parts: saved.append([dict(part) for part in parts]),
    )
    team.providers, team.caps = providers, caps

    return team


def together(team, *parts):
    async def work():
        Meeting.full = asyncio.Event()

        return await asyncio.gather(*(team.assign(name, f"Build {name}.", files, name, "") for name, files in parts))

    return asyncio.run(work())


CART = [write("app/cart.py", "def total():\n    return 42\n"), say("Cart done."), say(PASS)]
DOCS = [write("README.md", "# shop\nHow to run it.\n"), say("Docs done."), say(PASS)]


def test_parts_assigned_together_are_built_at_the_same_time_and_both_merged(workspace):
    team = crew(workspace, {"cart": list(CART), "docs": list(DOCS)}, wait_for=2)

    cart, docs = together(team, ("cart", ["app/cart.py"]), ("docs", ["README.md"]))

    assert Meeting.peak == 2 and "merged (app/cart.py)" in cart and "merged (README.md)" in docs
    assert (workspace / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 42\n"
    assert (workspace / "README.md").read_text(encoding="utf-8") == "# shop\nHow to run it.\n"
    assert [(part["name"], part["status"]) for part in team.state()] == [("cart", "merged"), ("docs", "merged")]
    assert not list((workspace.parent / ".team").iterdir()) and team.reserved == 0


def test_the_owner_sets_how_many_builders_work_at_once(workspace):
    saved = []
    team = crew(workspace, {"cart": list(CART), "docs": list(DOCS)}, saved=saved, builders_at_once=1)

    cart, docs = together(team, ("cart", ["app/cart.py"]), ("docs", ["README.md"]))

    assert Meeting.peak == 1 and "merged" in cart and "merged" in docs
    assert any(part["name"] == "docs" and part["note"] == "Waiting for a free builder" for board in saved for part in board)
    assert team.state()[1]["note"] == "1 file merged"  # the waiting note is gone once the part is built


def test_two_parts_assigned_in_the_same_moment_cannot_both_claim_a_file(workspace):
    team = crew(workspace, {"cart": list(CART), "docs": list(DOCS)})

    cart, docs = together(team, ("cart", ["app/"]), ("docs", ["app/cart.py"]))

    assert "merged" in cart and docs == "Error: app/cart.py is claimed by the part cart, which is not finished. A file belongs to one part at a time."
    assert [part["name"] for part in team.state()] == ["cart"]


def test_builders_at_work_together_cannot_take_the_job_past_its_limit(workspace):
    budget = Budget(MODEL, limit=3.0)
    team = crew(workspace, {"cart": list(CART), "docs": list(DOCS), "extra": []}, wait_for=2, budget=budget, helper_budget_dollars=2.0)

    async def work():
        Meeting.full = asyncio.Event()

        return await asyncio.gather(
            team.assign("cart", "Build cart.", ["app/cart.py"], "cart", ""), team.assign("docs", "Build docs.", ["README.md"], "docs", ""),
            team.assign("extra", "Build more.", ["app/extra.py"], "extra", ""),
        )

    cart, docs, extra = asyncio.run(work())

    assert "merged" in cart and "merged" in docs and extra == "Error: the job has no money left for another part."
    assert sorted(team.caps[:2]) == [1.0, 2.0]  # the second builder gets only what the first was not promised
    assert max(team.caps) <= 2.0 and team.reserved == 0


def test_one_part_failing_leaves_the_other_merged(workspace):
    team = crew(workspace, {"cart": [write("app/cart.py", "broken"), say("Done."), say(FAIL)], "docs": list(DOCS)}, wait_for=2, check_rounds=1)

    cart, docs = together(team, ("cart", ["app/cart.py"]), ("docs", ["README.md"]))

    assert "FAILED and nothing of it was merged" in cart and "merged (README.md)" in docs
    assert (workspace / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 0\n"


def test_a_lead_that_assigns_two_parts_in_one_turn_gets_them_built_together(workspace):
    team = crew(workspace, {"cart": list(CART), "docs": list(DOCS)}, wait_for=2)
    lead = FakeProvider([
        ModelReply(tool_calls=[
            ToolCall(id="1", name=ASSIGN_TOOL, arguments={"name": "cart", "task": "Fix total().", "files": ["app/cart.py"], "model": "cart", "check": ""}),
            ToolCall(id="2", name=ASSIGN_TOOL, arguments={"name": "docs", "task": "Write the README.", "files": ["README.md"], "model": "docs", "check": ""}),
        ]),
        say("Both parts are merged."),
    ])

    async def work():
        Meeting.full = asyncio.Event()

        return await run_agent("Ship the shop.", provider=lead, allowed_tools=["read_file", "write_file"], workspace=workspace, trusted=True, team=team)

    result = asyncio.run(work())

    assert Meeting.peak == 2 and result.text == "Both parts are merged." and len(lead.calls) == 2
    assert ["merged" in step["result"] for step in result.steps] == [True, True]
    assert "in the same turn" in next(t for t in team.tools() if t.name == ASSIGN_TOOL).description


# A part that is cut off carries on.

STEP_ONE = write("app/cart.py", "def total():\n    return 41\n")
STEP_TWO = write("app/cart.py", "def total():\n    return 42\n")


class Dies(FakeProvider):
    """A scripted model that goes away, as a server restart would, when its script runs out."""

    async def complete(self, messages, tools, system=None):
        if not self.replies:
            self.calls.append(list(messages))

            raise asyncio.CancelledError()

        return await super().complete(messages, tools, system)


def cut_off(workspace, saved, replies=None):
    """A team whose builder takes one step and is then cut off. Returns the team as it was left."""
    provider = Dies([STEP_ONE] if replies is None else replies)

    async def get_provider(model_id):
        return provider

    async def no_command(command, workspace=None, timeout=None, dev=False):
        return "Exit code 0.\nok"

    team = Team(
        {**DEFAULTS, "confirm": False}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], workspace, True, Budget(MODEL),
        get_provider=get_provider, run_command=no_command, save=lambda parts: saved.append([dict(part) for part in parts]),
    )

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(team.assign("cart", "Fix total().", ["app/cart.py"], "", ""))

    return team


def carried_on(workspace, board, replies, **settings):
    provider = FakeProvider(replies)

    async def get_provider(model_id):
        return provider

    async def no_command(command, workspace=None, timeout=None, dev=False):
        return "Exit code 0.\nok"

    team = Team(
        {**DEFAULTS, "confirm": False, **settings}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], workspace, True, Budget(MODEL),
        get_provider=get_provider, run_command=no_command, board=board,
    )

    return team, provider


def test_a_part_that_is_cut_off_keeps_its_copy_and_what_its_builder_had_done(workspace):
    saved = []
    team = cut_off(workspace, saved)
    part = team.parts[0]
    held = workspace.parent / ".team"

    assert part["status"] == "interrupted" and part["note"].endswith("Assign it again with the same name and its builder carries on from where it stopped.")
    assert saved[-1][0]["status"] == "interrupted" and saved[-1][0]["copy"] == part["copy"]  # the board that was saved knows where the copy is
    assert (held / part["copy"] / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 41\n"  # the builder's work so far
    assert (workspace / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 0\n"  # and none of it merged
    assert len(json.loads((held / f"{part['copy']}.json").read_text(encoding="utf-8"))["messages"]) >= 3


def test_assigned_again_the_builder_carries_on_from_its_last_step_in_the_same_copy(workspace):
    saved = []
    first = cut_off(workspace, saved)
    spent = first.state()[0]["dollars"]
    team, provider = carried_on(workspace, saved[-1], [STEP_TWO, say("Total fixed."), say(PASS)])

    assert team.state()[0]["status"] == "interrupted" and "carries on from where it stopped" in team.state()[0]["note"]

    answer = asyncio.run(team.assign("cart", "Fix total().", ["app/cart.py"], "", ""))
    sent = provider.calls[0]  # what the builder was sent when it carried on

    assert "merged (app/cart.py)" in answer and (workspace / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 42\n"
    assert sent[0] == {"role": "user", "content": "Fix total()."} and sent[-1]["content"] == checkpoints.RESUMED_TEXT
    assert any(m["role"] == "tool" and "Wrote" in m["content"] for m in sent)  # it can see the step it had already taken
    assert team.state()[0]["dollars"] >= spent and team.state()[0]["status"] == "merged" and "copy" not in team.parts[0]
    assert not list((workspace.parent / ".team").iterdir())  # the copy, its saved steps and its snapshots are gone once it is merged


def test_a_part_cut_off_while_being_checked_is_not_built_again(workspace):
    saved = []
    cut_off(workspace, saved, replies=[STEP_TWO, say("Total fixed.")])  # the builder finished, and the checker never answered
    team, provider = carried_on(workspace, saved[-1], [say(PASS)])

    answer = asyncio.run(team.assign("cart", "Fix total().", ["app/cart.py"], "", ""))

    assert "merged (app/cart.py)" in answer and "The builder's report:\nTotal fixed." in answer
    assert len(provider.calls) == 1 and provider.systems[0].startswith("You are the checker")  # only the checker ran


def test_a_part_whose_copy_has_gone_is_started_again(workspace):
    saved = []
    first = cut_off(workspace, saved)
    shutil.rmtree(workspace.parent / ".team" / first.parts[0]["copy"])
    team, provider = carried_on(workspace, saved[-1], [STEP_TWO, say("Total fixed."), say(PASS)])

    assert team.state()[0]["note"] == "The run stopped before this part was finished. Nothing of it was merged."

    answer = asyncio.run(team.assign("cart", "Fix total().", ["app/cart.py"], "", ""))

    assert "merged" in answer and provider.calls[0] == [{"role": "user", "content": "Fix total()."}]  # a fresh start


def test_stopping_the_job_leaves_the_part_ready_to_carry_on(workspace):
    stop = asyncio.Event()
    provider = FakeProvider([STEP_ONE, say("never sent")])

    async def get_provider(model_id):
        return provider

    def progress(event):
        if event.get("kind") == "result":
            stop.set()  # the user presses stop just after the builder's first step

    team = Team(
        {**DEFAULTS, "confirm": False}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], workspace, True, Budget(MODEL),
        get_provider=get_provider, stop=stop, progress=progress,
    )
    answer = asyncio.run(team.assign("cart", "Fix total().", ["app/cart.py"], "", ""))
    part = team.parts[0]

    assert answer.startswith("Part cart was stopped before it was finished and nothing of it was merged.")
    assert part["status"] == "interrupted" and (workspace.parent / ".team" / part["copy"]).is_dir() and team.saved(part) is not None
    assert (workspace / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 0\n"


def test_a_part_keeps_snapshots_of_its_own_files(workspace):
    saved = []
    team = cut_off(workspace, saved)
    part = team.parts[0]
    store = workspace.parent / ".team" / f"{part['copy']}.snapshots"
    snapshots = Snapshots(workspace.parent / ".team" / part["copy"], "part", store=store)

    if not snapshots.available():
        pytest.skip("git is not installed")

    assert (store / "HEAD").is_file() and "checkpoint 1" in snapshots.listing()
    assert not (workspace.parent / ".snapshots").exists()  # the lead's own snapshots are a different store


def test_startup_clears_the_copies_nobody_can_carry_on_and_keeps_the_rest(workspace):
    saved = []
    team = cut_off(workspace, saved)
    kept = team.parts[0]["copy"]
    held = workspace.parent / ".team"
    (held / "shop-deadbeef" / "app").mkdir(parents=True)
    (held / "shop-deadbeef.json").write_text("{}", encoding="utf-8")
    (held / "shop-deadbeef.snapshots").mkdir()

    assert unfinished_copies([saved[-1], None, [{"name": "docs", "status": "merged"}, {"name": "old", "status": "failed", "copy": "shop-deadbeef"}]]) == {kept}
    assert sweep(workspace.parent, keep={kept}) == 1
    assert sorted(path.name.split(".")[0] for path in held.iterdir()) == sorted([kept] * len(list(held.iterdir())))  # only the kept part's things are left
    assert (held / kept).is_dir() and (held / f"{kept}.json").is_file()
    assert sweep(workspace.parent) >= 1 and not list(held.iterdir())


def test_the_boards_of_runs_that_can_be_resumed_are_the_ones_whose_copies_are_kept(session):
    agent = Agent(name="Atlas", description="", gender="female", model_id="m", voice_id=None, headshot="", system_prompt="x")
    session.add(agent)
    session.commit()
    board = [{"name": "cart", "status": "building", "copy": "shop-1"}]
    session.add_all([
        RunRecord(agent_id=agent.id, goal="a", status="paused", team=board),
        RunRecord(agent_id=agent.id, goal="b", status="finished", team=[{"name": "x", "status": "interrupted", "copy": "shop-2"}]),
        RunRecord(agent_id=agent.id, goal="c", status="paused"),
    ])
    session.commit()

    assert unfinished_copies(checkpoints.resumable_boards(session)) == {"shop-1"}


# A builder that meets something outside its files asks, and loses nothing.

ASKS = "I fixed total(), but it calls tax() in app/tax.py, which returns the wrong sign.\nNEEDS: app/tax.py: tax() returns a negative number, so total() cannot be right"


def test_a_builder_is_told_to_ask_instead_of_working_around_a_problem_outside_its_files(workspace):
    team = make(workspace, [write("app/cart.py", "def total():\n    return 42\n"), say("Done."), say(PASS)])
    assign(team)
    told = team.provider.systems[0]

    assert "do not work around it" in told and "NEEDS: path/one.py, path/two.py: why they must change" in told


def test_a_builder_that_asks_for_more_files_is_blocked_with_its_work_kept(workspace):
    team = make(workspace, [write("app/cart.py", "def total():\n    return 42\n"), say(ASKS)])

    report = assign(team)
    part = team.parts[0]

    assert report.startswith("Part cart is BLOCKED and nothing of it was merged. Its builder needs to change files outside its claim: app/tax.py: tax() returns a negative number")
    assert "Assign it again with the same name and those files added to its list" in report
    assert part["status"] == "blocked" and part["note"].startswith("Needs a wider claim: app/tax.py")
    assert (workspace.parent / ".team" / part["copy"] / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 42\n"  # its work so far is kept
    assert "return 0" in (workspace / "app" / "cart.py").read_text(encoding="utf-8")  # and nothing is merged, and no checker was paid for
    assert unfinished_copies([team.record()]) == {part["copy"]}  # so a restart does not clear it away


def test_given_a_wider_claim_the_builder_carries_on_in_the_same_copy(workspace):
    replies = [
        write("app/cart.py", "def total():\n    return 42\n"), say(ASKS),
        write("app/tax.py", "def tax():\n    return 1\n", "2"), say("Both fixed."), say(PASS),
    ]
    team = make(workspace, replies)
    assign(team)
    copy = team.parts[0]["copy"]

    report = asyncio.run(team.assign("cart", "Make total() add up the cart.", ["app/cart.py", "app/tax.py"], "", ""))
    provider = team.provider
    carried = provider.calls[2]  # what the builder was sent when it carried on

    assert "merged (app/cart.py, app/tax.py)" in report and (workspace / "app" / "tax.py").read_text(encoding="utf-8") == "def tax():\n    return 1\n"
    assert carried[-1]["content"] == "The lead has answered what you asked for. These are now yours to change: app/cart.py, app/tax.py. Carry on with your part and report when it is done."
    assert any(m["role"] == "assistant" and "NEEDS: app/tax.py" in (m.get("content") or "") for m in carried)  # it remembers what it had done and asked
    assert "Only these are yours to change: app/cart.py, app/tax.py." in provider.systems[2]
    assert team.state()[0]["status"] == "merged" and not (workspace.parent / ".team" / copy).exists()


def test_a_blocked_part_does_not_hold_its_files_or_count_against_the_limit(workspace):
    team = make(workspace, [write("app/cart.py", "x"), say(ASKS), write("app/cart.py", "def total():\n    return 7\n", "2"), say("Done."), say(PASS)], max_parts=1)
    assign(team)

    other = asyncio.run(team.assign("cart-again", "Fix total() another way.", ["app/cart.py"], "", ""))  # the lead decides to do it differently

    assert "merged (app/cart.py)" in other


# The checker's own model.

def test_the_checker_uses_its_own_model_when_the_owner_sets_one(workspace):
    builder = FakeProvider([write("app/cart.py", "def total():\n    return 42\n"), say("Done.")])
    checker = FakeProvider([say(PASS)])
    providers = {MODEL: builder, "strong-model": checker}

    async def get_provider(model_id):
        if model_id not in providers:
            raise ValueError(f"Unknown model: {model_id}")

        return providers[model_id]

    budget = Budget(MODEL)
    team = Team({**DEFAULTS, "confirm": False, "checker_model": "strong-model"}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], workspace, True, budget, get_provider=get_provider)

    assert "merged" in asyncio.run(team.assign("cart", "Fix total().", ["app/cart.py"], "", ""))
    assert len(builder.calls) == 2 and len(checker.calls) == 1 and checker.systems[0].startswith("You are the checker")

    said = []
    team = Team(
        {**DEFAULTS, "confirm": False, "checker_model": "gone-model"}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], workspace, True, Budget(MODEL),
        get_provider=get_provider, progress=said.append,
    )
    builder.replies = [write("app/cart.py", "def total():\n    return 43\n"), say("Done."), say(PASS)]

    assert "merged" in asyncio.run(team.assign("cart", "Fix total().", ["app/cart.py"], "", ""))  # a model that has gone does not stop the build
    assert any("gone-model, is not available" in str(event) for event in said)
    assert DEFAULTS["checker_model"] == ""


# The project notes the whole team shares.

def test_a_note_from_one_builder_reaches_the_next_agent_and_the_lead(workspace):
    kept = []
    note = ModelReply(tool_calls=[ToolCall(id="n", name="team_note", arguments={"text": "Money is   held in pence, never pounds."})])
    team = make(workspace, [note, write("app/cart.py", "def total():\n    return 42\n"), say("Done."), say(PASS)])
    team.save_notes = kept.append

    assign(team)
    provider = team.provider

    assert team.notes == [{"by": "builder of cart", "text": "Money is held in pence, never pounds."}] and kept[-1] == team.notes
    assert "Project notes shared by the team" not in provider.systems[0]  # the builder started before there were any
    assert provider.systems[-1].endswith("Project notes shared by the team:\n- (builder of cart) Money is held in pence, never pounds.")  # the checker reads it
    assert team.board().endswith("Project notes shared by the team:\n- (builder of cart) Money is held in pence, never pounds.")
    assert [tool.name for tool in team.tools()] == [ASSIGN_TOOL, BOARD_TOOL, "team_note"]


def test_the_lead_can_add_a_note_and_notes_come_back_with_a_resumed_run(workspace):
    team = make(workspace, [])
    note = next(tool for tool in team.tools() if tool.name == "team_note")

    assert note.function(text="Use the name basket, not cart.") == "Noted. Everyone on the team sees it from their next step."
    assert note.function(text="   ") == "Error: a note needs some text."

    again = Team({**DEFAULTS, "confirm": False}, run_agent, "MacKenzie", MODEL, ["read_file"], workspace, True, Budget(MODEL), notes=team.notes)

    assert again.notes == [{"by": "lead", "text": "Use the name basket, not cart."}] and "(lead) Use the name basket" in again.system("builder", {"name": "x", "files": ["a"]})


def test_the_notes_do_not_grow_without_end(workspace):
    team = make(workspace, [])

    for number in range(80):
        team.add_note("lead", f"note {number} " + "x" * 2000)

    assert len(team.notes) == 60 and team.notes[0]["text"].startswith("note 20 ") and all(len(note["text"]) <= 600 for note in team.notes)


def test_the_notes_are_saved_with_the_run(session):
    from app.api.run_service import team_notes

    agent = Agent(name="Atlas", description="", gender="female", model_id="m", voice_id=None, headshot="", system_prompt="x")
    session.add(agent)
    session.commit()
    record = RunRecord(agent_id=agent.id, goal="Ship it", status="running")
    session.add(record)
    session.commit()

    notes, save = team_notes(session, record.id)

    assert notes == []

    save([{"by": "lead", "text": "Use pence."}])

    assert team_notes(session, record.id)[0] == [{"by": "lead", "text": "Use pence."}]
