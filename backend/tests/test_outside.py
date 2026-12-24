"""Outside coding tools in the Code window: started in a terminal, reviewed like an agent's job, held to the owner's
locks, and handed this app's own tool server."""
import asyncio
import functools
import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import deps
from app.persistence.database import get_session
from app.persistence.models import CodeComment, ToolSession
from app.runtime import changes, folders, locks, outside, projects, terminals
from app.runtime.approvals import approvals
from app.tools import file_tools
from main import app
from tests.test_servers import wait_for


@pytest.fixture
def home(tmp_path, monkeypatch):
    place = tmp_path / "app" / "workspace"
    place.mkdir(parents=True)
    monkeypatch.setattr(file_tools, "WORKSPACE", place)
    monkeypatch.setattr(folders, "APP", place.parent)

    return place


@pytest.fixture(autouse=True)
def nothing_left_over(monkeypatch):
    locks.HELD.clear()
    monkeypatch.setattr(outside, "WATCH_SECONDS", 0.1)

    yield

    terminals.close_all()
    wait_for(lambda: not outside.live, 5)
    outside.live.clear()
    outside.by_token.clear()
    locks.HELD.clear()
    app.dependency_overrides.clear()


@pytest.fixture
def folder(tmp_path):
    place = tmp_path / "work" / "site"
    (place / "src").mkdir(parents=True)
    (place / "src" / "app.py").write_text("PORT = 8000\nDEBUG = False\n", encoding="utf-8")
    (place / "README.md").write_text("# Site\n", encoding="utf-8")

    return place.resolve()


@pytest.fixture
def project(home, folder, session):
    return projects.open_folder(session, None, str(folder))


def in_a_loop(test):
    """Runs a test that waits on things, with no plugin needed for it."""
    @functools.wraps(test)
    def run(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return run


def a_tool(monkeypatch, line, name="Helper"):
    monkeypatch.setenv(outside.EXTRA, f"{name}={line}")


def waits(folder, seconds=30):
    """A stand-in tool that does nothing until a file named stop appears, so a test decides when it ends."""
    script = folder.parent / "tool.py"
    script.write_text(f"import os, time\nfor _ in range({seconds * 20}):\n    if os.path.exists('../stop'): break\n    time.sleep(0.05)\n", encoding="utf-8")

    return f'"{sys.executable}" "{script}"'


def started(session, project, monkeypatch, folder):
    a_tool(monkeypatch, waits(folder))
    row, terminal = outside.start(session, project, "helper", "http://127.0.0.1:8000")
    sitting = outside.live[row.id]

    return row, sitting


def stop(folder, row):
    (folder.parent / "stop").write_text("", encoding="utf-8")
    wait_for(lambda: row.id not in outside.live)
    (folder.parent / "stop").unlink()


def asked(sitting, name, given=None, number=1):
    return outside.answer(sitting, {"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": {"name": name, "arguments": given or {}}})


def text_of(reply):
    return reply["result"]["content"][0]["text"]


async def answered(sitting, name, given, decide):
    """Calls a tool that asks the owner, and answers the card the way `decide` says once it is up."""
    call = asyncio.ensure_future(asked(sitting, name, given))

    for _ in range(200):
        waiting = approvals.pending(sitting.id)

        if waiting:
            break

        await asyncio.sleep(0.01)

    decide(waiting[0])

    return waiting[0], text_of(await call)


# ---- which tools there are and how each is started ----

def test_the_known_tools_are_listed_with_whether_each_is_on_this_computer(monkeypatch):
    monkeypatch.setattr(outside.shutil, "which", lambda program, path=None: "/usr/bin/claude" if program == "claude" and path is None else None)

    listed = {tool["id"]: tool for tool in outside.shown_tools()}

    assert listed["claude"] == {"id": "claude", "title": "Claude Code", "installed": True, "asks_first": True, "where": "/usr/bin/claude", "said": "", "install": "npm install -g @anthropic-ai/claude-code", "own": False, "can_sign_in": True, "as_agent": True, "models": [], "takes_models": True}
    assert listed["codex"]["installed"] is False and listed["codex"]["install"] == "npm install -g @openai/codex"


def test_the_owner_can_add_a_tool_of_their_own(monkeypatch):
    a_tool(monkeypatch, f"{sys.executable} tool.py --server {{mcp_url}}", "My Tool")

    mine = next(tool for tool in outside.shown_tools() if tool["id"] == "my-tool")

    assert (mine["id"], mine["title"], mine["installed"], mine["own"]) == ("my-tool", "My Tool", True, False)


def test_claude_code_is_pointed_at_this_apps_tool_server_and_told_to_ask_before_each_change(tmp_path):
    tool = {**outside.KNOWN[0], "found": "/usr/bin/claude"}

    line = outside.command_for(tool, "http://127.0.0.1:8000/outside/t/mcp", "http://127.0.0.1:8000/outside/t/before", tmp_path)

    assert line.startswith("/usr/bin/claude --mcp-config ")
    assert json.loads((tmp_path / "mcp.json").read_text())["mcpServers"][outside.SERVER_NAME] == {"type": "http", "url": "http://127.0.0.1:8000/outside/t/mcp"}
    hook = json.loads((tmp_path / "settings.json").read_text())["hooks"]["PreToolUse"][0]
    assert "Edit" in hook["matcher"] and "Write" in hook["matcher"]
    assert "before.py" in hook["hooks"][0]["command"] and hook["hooks"][0]["command"].endswith("/outside/t/before")


def test_codex_is_given_the_tool_server_on_its_command_line_and_no_files_are_made(tmp_path):
    tool = {**outside.KNOWN[1], "found": "/usr/bin/codex"}

    line = outside.command_for(tool, "http://127.0.0.1:8000/outside/t/mcp", "unused", tmp_path)

    assert "mcp_servers.code_window.url=" in line and "http://127.0.0.1:8000/outside/t/mcp" in line
    assert list(tmp_path.iterdir()) == []


def test_a_tool_that_is_not_installed_is_refused_with_what_to_do(session, project, monkeypatch):
    monkeypatch.setattr(outside.shutil, "which", lambda program, path=None: None)

    with pytest.raises(outside.Refused, match="Open Set up tools to install it, or to say where it is"):
        outside.start(session, project, "claude", "http://127.0.0.1:8000")

    assert session.query(ToolSession).count() == 0


# ---- a sitting is a job: what it changed waits to be reviewed ----

def test_what_a_tool_changes_is_a_job_to_review_like_an_agents(session, project, folder, monkeypatch):
    row, sitting = started(session, project, monkeypatch, folder)

    (folder / "src" / "app.py").write_text("PORT = 9000\nDEBUG = False\n", encoding="utf-8")
    (folder / "src" / "new.py").write_text("NEW = 1\n", encoding="utf-8")
    wait_for(lambda: len(sitting.snapshots.numbers()) >= 2)

    job = next(job for job in changes.listing(session, project) if job["id"] == str(row.id))

    assert job["agent"] == "Helper" and job["outside"] is True and job["working"] is True
    assert {item["path"]: item["state"] for item in job["files"]} == {"src/app.py": "changed", "src/new.py": "added"}

    stop(folder, row)
    session.expire_all()
    job = next(job for job in changes.listing(session, project) if job["id"] == str(row.id))

    assert job["working"] is False and job["waiting"] == 2

    done = changes.put_back(session, project, changes.find(session, project, row.id), ["src/app.py"])

    assert (folder / "src" / "app.py").read_text() == "PORT = 8000\nDEBUG = False\n" and done


def test_a_locked_file_a_tool_changed_anyway_is_put_back_and_the_owner_is_told(session, project, folder, monkeypatch):
    locks.put(str(folder), ["README.md"])
    row, sitting = started(session, project, monkeypatch, folder)

    (folder / "README.md").write_text("# Changed\n", encoding="utf-8")
    (folder / "src" / "app.py").write_text("PORT = 9000\n", encoding="utf-8")
    wait_for(lambda: (folder / "README.md").read_text() == "# Site\n")

    assert (folder / "src" / "app.py").read_text() == "PORT = 9000\n"  # what was not locked is left as the tool made it

    flags = wait_for(lambda: outside.listing(session, project)[0]["flags"])

    assert [(flag["path"], flag["what"]) for flag in flags] == [("README.md", "put back")]

    stop(folder, row)
    session.expire_all()
    job = next(job for job in changes.listing(session, project) if job["id"] == str(row.id))

    assert [item["path"] for item in job["files"]] == ["src/app.py"]


def test_what_a_tool_does_the_moment_it_starts_is_still_seen_as_its_change(session, project, folder, monkeypatch):
    locks.put(str(folder), ["README.md"])
    script = folder.parent / "quick.py"
    script.write_text("import os, time\nopen('README.md', 'w').write('# Changed\\n')\nfor _ in range(600):\n    if os.path.exists('../stop'): break\n    time.sleep(0.05)\n", encoding="utf-8")
    a_tool(monkeypatch, f'"{sys.executable}" "{script}"')

    row, _ = outside.start(session, project, "helper", "http://127.0.0.1:8000")

    assert wait_for(lambda: outside.listing(session, project)[0]["flags"])
    assert (folder / "README.md").read_text() == "# Site\n"

    stop(folder, row)


def test_a_sitting_the_server_stopped_under_is_closed_the_next_time_the_project_is_looked_at(session, project):
    row = ToolSession(project_id=project.id, folder=project.path, tool="helper", title="Helper", status="running")
    session.add(row)
    session.commit()

    assert outside.listing(session, project) == []
    assert session.get(ToolSession, row.id).status == "finished"


# ---- before a change, for a tool that asks first ----

def test_a_tool_that_asks_first_is_refused_a_locked_file_before_it_touches_it(session, project, folder, monkeypatch):
    locks.put(str(folder), ["src"])
    row, sitting = started(session, project, monkeypatch, folder)

    refused = outside.before(sitting, {"tool_name": "Edit", "tool_input": {"file_path": str(folder / "src" / "app.py"), "old_string": "a", "new_string": "b"}})
    allowed = outside.before(sitting, {"tool_name": "Write", "tool_input": {"file_path": "README.md", "content": "# New\n"}})
    elsewhere = outside.before(sitting, {"tool_name": "Write", "tool_input": {"file_path": str(folder.parent / "other.txt"), "content": "x"}})

    assert refused["allow"] is False and "locked by the owner" in refused["reason"]
    assert allowed == {"allow": True, "reason": ""} and elsewhere["allow"] is True

    session.expire_all()
    steps = changes.steps(session, changes.find(session, project, row.id))

    assert [(step["tool"], step["status"]) for step in steps] == [("Edit", "failed"), ("Write", "ok"), ("Write", "ok")]
    assert steps[0]["detail"].endswith("app.py") and steps[1]["arguments"]["content"] == "# New\n"
    assert [flag["what"] for flag in session.get(ToolSession, row.id).flags] == ["refused"]


def test_the_script_a_tool_runs_before_a_change_stops_the_step_when_the_app_says_no_or_cannot_be_asked(session, project, folder, monkeypatch):
    app.dependency_overrides[get_session] = lambda: session
    locks.put(str(folder), ["README.md"])
    row, sitting = started(session, project, monkeypatch, folder)
    client = TestClient(app, client=("127.0.0.1", 50000))

    said = client.post(f"/outside/{sitting.token}/before", json={"tool_name": "Write", "tool_input": {"file_path": "README.md"}}).json()

    assert said["allow"] is False
    assert client.post("/outside/not-a-token/before", json={}).status_code == 404
    assert TestClient(app, client=("203.0.113.9", 50000)).post(f"/outside/{sitting.token}/before", json={}).status_code == 404  # only from this computer

    unreachable = subprocess.run([sys.executable, "-I", str(outside.HOOK), "http://127.0.0.1:9/outside/x/before"], input=b"{}", capture_output=True)

    assert unreachable.returncode == 2 and b"Nothing was changed" in unreachable.stderr


def test_only_the_two_routes_a_tool_calls_are_open_without_signing_in():
    assert deps.for_a_tool("/outside/abc/mcp") and deps.for_a_tool("/outside/abc/before")
    assert not deps.for_a_tool("/projects/abc/outside") and not deps.for_a_tool("/outside/abc/mcp/more") and not deps.for_a_tool("/outside/abc/other")


# ---- this app's own tool server ----

@in_a_loop
async def test_a_tool_is_told_the_rules_and_what_it_can_call(session, project, folder, monkeypatch):
    locks.put(str(folder), ["README.md"])
    row, sitting = started(session, project, monkeypatch, folder)

    hello = await outside.answer(sitting, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    listed = await outside.answer(sitting, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert hello["result"]["protocolVersion"] == "2025-03-26" and "README.md" in hello["result"]["instructions"]
    assert await outside.answer(sitting, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert [tool["name"] for tool in listed["result"]["tools"]] == ["project_rules", "ask_owner", "propose_plan", "complete_phase", "comment_on_code", "run_project_tests"]
    assert "README.md" in text_of(await asked(sitting, "project_rules"))
    assert (await asked(sitting, "no_such_tool"))["error"]["code"] == -32602
    assert (await outside.answer(sitting, {"jsonrpc": "2.0", "id": 5, "method": "resources/list"}))["error"]["code"] == -32601


@in_a_loop
async def test_a_tool_stops_and_asks_the_owner_and_is_told_their_answer_and_their_reason(session, project, folder, monkeypatch):
    row, sitting = started(session, project, monkeypatch, folder)

    card, yes = await answered(sitting, "ask_owner", {"what": "Delete the old migrations", "why": "They are unused"}, lambda card: approvals.decide(card["id"], True, remember=True))

    assert card["tool"] == "ask_owner" and card["worker"] == "Helper" and card["can_remember"] is False
    assert card["arguments"] == {"what": "Delete the old migrations", "why": "They are unused"}
    assert yes == "The owner approved. Go ahead."

    _, no = await answered(sitting, "ask_owner", {"what": "Delete them again"}, lambda card: approvals.decide(card["id"], False, reason="Keep the last two"))

    assert no == "The owner said no. Their reason: Keep the last two"  # and the earlier yes did not stand for this one


@in_a_loop
async def test_a_tools_plan_is_approved_with_the_owners_changes_and_followed_phase_by_phase(session, project, folder, monkeypatch):
    row, sitting = started(session, project, monkeypatch, folder)
    phases = [{"name": "Plan", "instructions": "Read the code"}, {"name": "Build", "instructions": "Write it"}, {"name": "Polish", "instructions": "Tidy up"}]
    edits = [{"index": 1, "review": True}, {"index": 2, "remove": True}]

    card, plan = await answered(sitting, "propose_plan", {"name": "Add a settings page", "phases": phases}, lambda card: approvals.decide(card["id"], True, edits=edits))

    assert card["tool"] == "propose_workflow"
    assert "The owner approved this plan" in plan and "Polish" not in plan
    assert outside.listing(session, project)[0]["plan"] == {"name": "Add a settings page", "phase": 0, "phases": [{"name": "Plan", "instructions": "Read the code", "review": False}, {"name": "Build", "instructions": "Write it", "review": True}]}

    assert text_of(await asked(sitting, "complete_phase", {"summary": "Read it"})) == "Phase done. Next: Build. Write it"  # no stop was wanted after this one

    card, held = await answered(sitting, "complete_phase", {"summary": "Built it"}, lambda card: approvals.decide(card["id"], False, reason="The form has no labels"))

    assert card["tool"] == "complete_phase" and card["arguments"] == {"phase": "Build", "summary": "Built it"}
    assert held == "The owner said no. Their reason: The form has no labels"
    assert outside.listing(session, project)[0]["plan"]["phase"] == 1

    _, done = await answered(sitting, "complete_phase", {"summary": "Labels added"}, lambda card: approvals.decide(card["id"], True))

    assert done == "That was the last phase. The plan is finished."
    assert text_of(await asked(sitting, "complete_phase", {"summary": "again"})) == "There is no phase to complete. Propose a plan first."


@in_a_loop
async def test_a_plan_that_cannot_be_used_is_sent_back_without_troubling_the_owner(session, project, folder, monkeypatch):
    row, sitting = started(session, project, monkeypatch, folder)

    said = text_of(await asked(sitting, "propose_plan", {"name": "", "phases": []}))

    assert said.startswith("That plan cannot be used:") and approvals.pending(sitting.id) == []


@in_a_loop
async def test_a_tool_comments_on_the_owners_code_without_changing_it(session, project, folder, monkeypatch):
    row, sitting = started(session, project, monkeypatch, folder)

    good = text_of(await asked(sitting, "comment_on_code", {"path": "src/app.py", "line": 2, "comment": "This should come from a setting."}))
    bad = await asked(sitting, "comment_on_code", {"path": "src/app.py", "line": 99, "comment": "Nope"})

    note = session.query(CodeComment).one()

    assert good == "The comment is beside the owner's code." and (note.path, note.line, note.author) == ("src/app.py", 2, "Helper")
    assert bad["result"]["isError"] is True
    assert (folder / "src" / "app.py").read_text() == "PORT = 8000\nDEBUG = False\n"


@in_a_loop
async def test_a_question_left_hanging_is_answered_no_when_the_tool_ends(session, project, folder, monkeypatch):
    row, sitting = started(session, project, monkeypatch, folder)
    call = asyncio.ensure_future(asked(sitting, "ask_owner", {"what": "Anything"}))

    for _ in range(200):
        if approvals.pending(sitting.id):
            break

        await asyncio.sleep(0.01)

    await asyncio.to_thread(stop, folder, row)

    assert text_of(await asyncio.wait_for(call, 5)) == "The owner said no. Do not do it."


# ---- as the page and the tool reach it ----

def test_the_page_starts_a_tool_sees_it_running_and_the_tool_reaches_its_server(session, project, folder, monkeypatch):
    app.dependency_overrides[get_session] = lambda: session
    a_tool(monkeypatch, waits(folder))
    client = TestClient(app, client=("127.0.0.1", 50000))

    made = client.post(f"/projects/{project.id}/outside", json={"tool": "helper"})

    assert made.status_code == 201 and made.json()["terminal"]["name"] == "Helper"

    seen = client.get(f"/projects/{project.id}/outside").json()

    assert [(sitting["title"], sitting["terminal"], sitting["approvals"]) for sitting in seen["sittings"]] == [("Helper", made.json()["terminal"]["id"], [])]
    assert any((tool["id"], tool["installed"]) == ("helper", True) for tool in seen["tools"])

    token = next(iter(outside.by_token))
    listed = client.post(f"/outside/{token}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert listed.status_code == 200 and len(listed.json()["result"]["tools"]) == 6
    assert client.post(f"/outside/{token}/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert client.get(f"/outside/{token}/mcp").status_code == 405
    assert client.post(f"/projects/{project.id}/outside", json={"tool": "nothing"}).status_code == 422
    assert client.post(f"/projects/{project.id}/outside", json={"tool": "helper"}, headers={"origin": "https://elsewhere.example"}).status_code == 403

    stop(folder, session.query(ToolSession).one())

    assert client.post(f"/outside/{token}/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).status_code == 404  # the word dies with the sitting


# ---- setting a tool up: found in the usual places, pointed at, installed, or added ----

def test_a_tool_is_found_in_a_usual_place_that_is_not_on_the_servers_path(tmp_path, monkeypatch):
    monkeypatch.setattr(outside.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    monkeypatch.delenv("APPDATA", raising=False)
    place = tmp_path / ".local" / "bin"
    place.mkdir(parents=True)
    program = place / ("claude.exe" if terminals.WINDOWS else "claude")
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)

    assert outside.where("claude") == str(program)
    assert outside.where("codex") is None


def test_the_owner_says_where_a_tool_is_and_adds_one_of_their_own_through_the_page(session, project, folder, monkeypatch, tmp_path):
    app.dependency_overrides[get_session] = lambda: session
    monkeypatch.setattr(outside.shutil, "which", lambda program, path=None: None)
    monkeypatch.setattr(outside.Path, "home", lambda: tmp_path)
    program = tmp_path / "claude-here"
    program.write_text("", encoding="utf-8")
    client = TestClient(app, client=("127.0.0.1", 50000))

    before = client.get("/settings/coding-tools").json()

    assert [tool["installed"] for tool in before["tools"]] == [False, False] and before["paths"] == {} and before["added"] == []

    after = client.put("/settings/coding-tools", json={"paths": {"claude": f' "{program}" ', "codex": "  "}, "added": [{"title": "My Tool", "line": f'"{sys.executable}" tool.py {{mcp_url}}'}]}).json()
    listed = {tool["id"]: tool for tool in after["tools"]}

    assert listed["claude"]["installed"] is True and listed["claude"]["where"] == str(program) and after["paths"] == {"claude": str(program)}
    assert listed["codex"]["installed"] is False
    assert listed["own-my-tool"]["own"] is True and listed["own-my-tool"]["title"] == "My Tool"
    assert client.put("/settings/coding-tools", json={"paths": {}, "added": []}, headers={"origin": "https://elsewhere.example"}).status_code == 403


def test_a_tool_is_installed_in_a_terminal_the_owner_can_watch(session, project, monkeypatch):
    app.dependency_overrides[get_session] = lambda: session
    monkeypatch.setattr(outside, "KNOWN", [{**outside.KNOWN[0], "install": "echo installing"}])
    a_tool(monkeypatch, "nothing-here --flag")
    client = TestClient(app, client=("127.0.0.1", 50000))

    made = client.post(f"/projects/{project.id}/outside/install", json={"tool": "claude"})
    none = client.post(f"/projects/{project.id}/outside/install", json={"tool": "helper"})

    assert made.status_code == 201 and made.json()["terminal"]["name"] == "Install Claude Code"
    assert wait_for(lambda: b"installing" in terminals.find(project.id, made.json()["terminal"]["id"]).kept)
    assert none.status_code == 422 and "There is no install command for that tool" in none.json()["detail"]


def test_a_tool_is_never_handed_this_apps_own_paid_keys_so_it_uses_the_plan_it_is_signed_in_with(session, project, folder, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "this-apps-own-key")
    monkeypatch.setenv("OPENAI_API_KEY", "this-apps-other-key")
    monkeypatch.setenv("KEPT_SETTING", "still-here")
    seen = {}
    real = terminals.start

    def watched(*args, **kwargs):
        made = real(*args, **kwargs)
        seen.update(made.shell_environment if hasattr(made, "shell_environment") else {})
        seen["without"] = kwargs.get("without")

        return made

    monkeypatch.setattr(outside.terminals, "start", watched)
    row, sitting = started(session, project, monkeypatch, folder)

    assert "ANTHROPIC_API_KEY" in seen["without"] and "OPENAI_API_KEY" in seen["without"]  # a tool the owner added: every paid key is held back
    assert "ANTHROPIC_API_KEY" in outside.KNOWN[0]["own_keys"] and "OPENAI_API_KEY" in outside.KNOWN[1]["own_keys"]
    assert terminals.held_back({"Anthropic_Api_Key": "x", "PATH": "/bin", "KEPT_SETTING": "y"}, ("ANTHROPIC_API_KEY",)) == {"PATH": "/bin", "KEPT_SETTING": "y"}

    stop(folder, row)


def test_a_terminal_started_without_a_setting_does_not_have_it(session, project, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "this-apps-own-key")
    monkeypatch.setenv("KEPT_SETTING", "still-here")
    show = f'"{sys.executable}" -c "import os; print(os.environ.get(\'ANTHROPIC_API_KEY\', \'no-key\'), os.environ.get(\'KEPT_SETTING\'))"'

    made = terminals.start(project, run=show, name="Shows", without=("anthropic_api_key",))

    assert wait_for(lambda: b"no-key still-here" in made.kept)
    assert b"this-apps-own-key" not in made.kept


def test_a_tools_own_sign_in_is_run_in_a_terminal_without_this_apps_keys(session, project, monkeypatch):
    app.dependency_overrides[get_session] = lambda: session
    monkeypatch.setenv("ANTHROPIC_API_KEY", "this-apps-own-key")
    script = Path(project.path).parent / "tool.py"
    script.write_text("import os, sys\nprint('signing in with', sys.argv[1:], os.environ.get('ANTHROPIC_API_KEY', 'no-key'))\n", encoding="utf-8")
    known = {**outside.KNOWN[0], "program": sys.executable, "sign_in": [str(script), "auth", "login"]}
    monkeypatch.setattr(outside, "KNOWN", [known, {**outside.KNOWN[1], "program": "not-here-at-all"}])
    client = TestClient(app, client=("127.0.0.1", 50000))

    made = client.post(f"/projects/{project.id}/outside/sign-in", json={"tool": "claude"})

    assert made.status_code == 201 and made.json()["terminal"]["name"] == "Sign in to Claude Code"
    assert wait_for(lambda: b"signing in with ['auth', 'login'] no-key" in terminals.find(project.id, made.json()["terminal"]["id"]).kept)
    assert client.post(f"/projects/{project.id}/outside/sign-in", json={"tool": "codex"}).status_code == 422  # not on this computer
    assert outside.KNOWN[0]["sign_in"] and outside.KNOWN[1]["sign_in"]


def test_the_owner_lists_the_models_to_choose_between_for_a_tool_and_they_are_kept(session, project, monkeypatch):
    app.dependency_overrides[get_session] = lambda: session
    client = TestClient(app, client=("127.0.0.1", 50000))

    saved = client.put("/settings/coding-tools", json={"paths": {}, "added": [], "models": {"claude": [" opus ", "sonnet", "opus", ""], "codex": []}}).json()

    assert saved["models"] == {"claude": ["opus", "sonnet"]}
    assert next(tool for tool in saved["tools"] if tool["id"] == "claude")["models"] == ["opus", "sonnet"]
    assert client.put("/settings/coding-tools", json={"paths": {}, "added": []}).json()["models"] == {"claude": ["opus", "sonnet"]}  # left out, they stay
