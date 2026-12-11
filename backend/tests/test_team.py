import asyncio

import pytest
from fastapi.testclient import TestClient

from app.api.run_service import team_board
from app.persistence.database import get_session
from app.persistence.models import Agent, RunRecord
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import pricing
from app.runtime.agents import run_agent
from app.runtime.pricing import Budget, current_budget
from app.runtime.swarm import DEFAULTS
from app.runtime.team import ASSIGN_TOOL, BOARD_TOOL, Team, claimed, hashes, overlap, verdict_of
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

    assert report == "Part cart was passed by the checker but NOT merged, because it changed files outside its claim (README.md). Assign it again or do it yourself."
    assert (workspace / "README.md").read_text(encoding="utf-8") == "# shop\n" and "return 0" in (workspace / "app" / "cart.py").read_text(encoding="utf-8")
    assert team.state()[0]["status"] == "conflict"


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

    assert team.merge(part, other, copy_before) == (["README.md"], None) and not (workspace / "README.md").exists()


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
