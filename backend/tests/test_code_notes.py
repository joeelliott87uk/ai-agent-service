import subprocess
import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.chat import Pointed
from app.persistence.database import get_session
from app.persistence.models import Agent, CodeComment
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import checks, code_notes, folders, locks, projects, servers, terminals
from app.runtime.types import ModelInfo, ModelReply, ToolCall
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
def nothing_left_over():
    locks.HELD.clear()
    checks.last.clear()

    yield

    terminals.close_all()
    locks.HELD.clear()
    checks.last.clear()


@pytest.fixture
def folder(tmp_path):
    place = tmp_path / "work" / "site"
    (place / "src").mkdir(parents=True)
    (place / "src" / "app.py").write_text("PORT = 8000\nDEBUG = False\nWORKERS = 2\n", encoding="utf-8")
    (place / "README.md").write_text("# Site\n", encoding="utf-8")

    return place.resolve()


@pytest.fixture
def project(home, folder, session):
    return projects.open_folder(session, None, str(folder))


@pytest.fixture
def provider(session, monkeypatch):
    fake = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


@pytest.fixture
def agent(session, project):
    made = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.", autonomous=True, tools=["read_file", "write_file", "run_command"])
    session.add(made)
    session.commit()
    projects.let_in(session, project, made)

    return made


def pointed(session, folder, *items):
    return code_notes.pointed_note(session, folder, [Pointed(**item) for item in items])


# Pointing at things.

def test_a_file_and_a_folder_the_user_points_at_are_named_to_the_agent(session, project, folder):
    told = pointed(session, folder, {"kind": "file", "path": "src/app.py"}, {"kind": "folder", "path": "src"})

    assert told == f"{code_notes.POINTED_NOTE}\n- the file src/app.py\n- the folder src, and what is in it"


def test_what_is_not_in_the_project_is_never_named(session, project, folder, tmp_path):
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")

    assert pointed(session, folder, {"kind": "file", "path": "../../secret.txt"}, {"kind": "file", "path": "src/gone.py"}, {"kind": "folder", "path": ""}) == ""
    assert pointed(session, folder) == ""


def test_selected_lines_go_with_their_text(session, project, folder):
    told = pointed(session, folder, {"kind": "selection", "path": "src/app.py", "first": 2, "last": 3, "text": "DEBUG = False\nWORKERS = 2"})

    assert told.endswith("- lines 2 to 3 of src/app.py, which they selected:\nDEBUG = False\nWORKERS = 2")
    assert "- line 2 of src/app.py" in pointed(session, folder, {"kind": "selection", "path": "src/app.py", "first": 2, "last": 2, "text": "DEBUG = False"})


def test_the_end_of_a_terminal_is_read_from_the_terminal_itself(session, project, folder):
    terminal = terminals.start(project, run="echo building; echo 'error: port in use'", name="Build")
    wait_for(lambda: terminal.ended)

    told = pointed(session, folder, {"kind": "terminal", "terminal": terminal.id}, {"kind": "terminal", "terminal": "not-one"})

    assert '- the end of what their terminal "Build" printed:' in told and told.rstrip().endswith("error: port in use")
    assert told.count("- the end of") == 1  # a terminal that is not the project's is left out


def test_the_users_own_uncommitted_changes_come_from_git(session, project, folder):
    assert "not kept in Git" in pointed(session, folder, {"kind": "changes"})

    def git(*words):
        subprocess.run(["git", "-C", str(folder), "-c", "user.name=T", "-c", "user.email=t@example.com", *words], check=True, capture_output=True)

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "first")

    assert "There are none" in pointed(session, folder, {"kind": "changes"})

    (folder / "src" / "app.py").write_text("PORT = 9000\nDEBUG = False\nWORKERS = 2\n", encoding="utf-8")
    (folder / "new.py").write_text("x = 1\n", encoding="utf-8")
    told = pointed(session, folder, {"kind": "changes"})

    assert "-PORT = 8000" in told and "+PORT = 9000" in told and "New files that Git does not follow yet, which you can read: new.py" in told


def test_what_is_pointed_at_reaches_the_agent_with_the_message_and_it_gets_the_projects_tools(session, project, agent, provider):
    provider.replies = [ModelReply(message="Looks fine.")]

    sent = TestClient(app).post("/chat", json={"message": "Is this needed?", "agent_id": str(agent.id), "context": [{"kind": "file", "path": "src/app.py"}]})

    assert sent.json()["response"] == "Looks fine."
    assert "- the file src/app.py" in provider.systems[0]
    assert {"comment_on_code", "run_project_tests"} <= set(provider.tool_names[0])


def test_an_agent_outside_a_project_is_told_nothing_of_the_kind(session, home, provider):
    alone = Agent(name="Solo", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.")
    session.add(alone)
    session.commit()
    provider.replies = [ModelReply(message="Hello.")]

    TestClient(app).post("/chat", json={"message": "Hi", "agent_id": str(alone.id), "context": [{"kind": "file", "path": "src/app.py"}]})

    assert code_notes.POINTED_NOTE not in provider.systems[0] and "comment_on_code" not in provider.tool_names[0]


# Comments on the owner's code.

def test_an_agent_comments_on_lines_and_the_owner_resolves_them(session, project, agent, provider):
    provider.replies = [
        ModelReply(tool_calls=[
            ToolCall(id="1", name="comment_on_code", arguments={"path": "src/app.py", "line": 2, "comment": "DEBUG should come from the environment."}),
            ToolCall(id="2", name="comment_on_code", arguments={"path": "src/app.py", "line": 1, "end_line": 3, "comment": "These three belong in a settings object."}),
            ToolCall(id="3", name="comment_on_code", arguments={"path": "src/app.py", "line": 9, "comment": "Past the end."}),
            ToolCall(id="4", name="comment_on_code", arguments={"path": "../elsewhere.py", "line": 1, "comment": "Not in the project."}),
        ]),
        ModelReply(message="Two comments left."),
    ]
    client = TestClient(app)
    client.post("/chat", json={"message": "Review my code.", "agent_id": str(agent.id), "context": [{"kind": "changes"}]})

    results = [message["content"] for message in provider.calls[1] if message["role"] == "tool"]

    assert results[0] == "Your comment is on src/app.py, line 2. The user sees it there in their editor."
    assert results[2] == "Error: src/app.py has 3 lines, so lines 9 to 9 are not in it." and results[3] == "Error: ../elsewhere.py is not a file in this project."

    found = client.get(f"/projects/{project.id}/comments").json()

    assert [(item["path"], item["line"], item["end_line"], item["author"]) for item in found] == [("src/app.py", 1, 3, "Atlas"), ("src/app.py", 2, 2, "Atlas")]
    assert (project.path and (projects.Path(project.path) / "src" / "app.py").read_text(encoding="utf-8")) == "PORT = 8000\nDEBUG = False\nWORKERS = 2\n"  # a comment changes nothing

    assert client.post(f"/projects/{project.id}/comments/{found[0]['id']}/resolve").status_code == 204
    assert [item["line"] for item in client.get(f"/projects/{project.id}/comments").json()] == [2]
    assert client.post(f"/projects/{project.id}/comments/{uuid.uuid4()}/resolve").status_code == 404


def test_a_removed_comment_is_marked_and_kept_and_an_empty_one_is_refused(session, project):
    row, problem = code_notes.add(session, project, "src/app.py", 1, None, "  ", "Atlas")

    assert row is None and problem == "A comment needs something to say."

    row, _ = code_notes.add(session, project, "src/app.py", 1, None, "Use a setting.", "Atlas")
    code_notes.settle(session, project, row.id, remove=True)

    assert code_notes.comments(session, project) == [] and session.get(CodeComment, row.id).deleted_at is not None

    with pytest.raises(LookupError):
        code_notes.settle(session, project, row.id)


# The project's tests.

def node_tests(folder, script):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "package.json").write_text('{"scripts": {"test": "%s"}}' % script, encoding="utf-8")


def test_tests_are_found_by_the_projects_files(session, project, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    monkeypatch.setattr(checks.shutil, "which", lambda program: f"/usr/bin/{program}")
    node_tests(folder / "frontend", "vitest")
    node_tests(folder / "docs", 'echo \\"Error: no test specified\\" && exit 1')  # what a new package says where its tests would be
    (folder / "backend" / "tests").mkdir(parents=True)

    found = checks.listing(project)

    assert [(tests["key"], tests["command"], tests["state"], tests["ready"]) for tests in found] == [
        ("Python tests:backend", "python -m pytest -q", "never", True), ("Node tests:frontend", "npm test", "never", True),
    ]


def test_running_the_tests_says_how_they_ended_and_whether_the_files_have_changed_since(session, project, folder, monkeypatch):
    monkeypatch.setattr(checks, "KINDS", (lambda place, top: {"name": "Unit tests", "command": "test -f passes && echo 3 passed", "needs": []} if place == top else None,))
    client = TestClient(app)
    app.dependency_overrides[get_session] = lambda: session
    path = f"/projects/{project.id}/tests"

    try:
        started = client.post(f"{path}/run", json={}).json()

        assert [terminal["name"] for terminal in started] == ["Unit tests"]

        failed = wait_for(lambda: next((tests for tests in client.get(path).json() if tests["state"] != "running"), None))

        assert (failed["state"], failed["code"], failed["covers_now"], failed["terminal"]) == ("failed", 1, True, started[0]["id"])

        (folder / "passes").write_text("", encoding="utf-8")  # the fix

        assert client.get(path).json()[0]["covers_now"] is False  # that result was from before the change

        client.post(f"{path}/run", json={"key": "Unit tests:"})
        passed = wait_for(lambda: next((tests for tests in client.get(path).json() if tests["state"] == "passed"), None))

        assert passed["covers_now"] is True and len(terminals.open_terminals) == 1  # the run before it was closed
        assert client.post(f"{path}/run", json={"key": "No such tests:"}).status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_a_project_without_tests_says_so(session, project):
    with pytest.raises(servers.Refused, match="No tests were found"):
        checks.run(project)

    assert checks.run_and_wait(project) == "Error: No tests were found in this project."


def test_an_agent_runs_the_tests_only_after_a_yes_and_is_told_the_end_of_what_they_printed(session, project, monkeypatch):
    monkeypatch.setattr(checks, "KINDS", (lambda place, top: {"name": "Unit tests", "command": "echo 2 passed, 1 failed; exit 1", "needs": []} if place == top else None,))
    tool = next(tool for tool in code_notes.tools(session.get_bind(), project.id, "Atlas", None) if tool.name == "run_project_tests")

    assert tool.needs_approval is True and tool.permission == "run_command"  # they run on the owner's computer, so the owner is asked first

    told = tool.function()

    assert told.startswith("Unit tests: failed with exit code 1.") and "2 passed, 1 failed" in told
    assert checks.listing(project)[0]["state"] == "failed"  # and the page shows the same result


# ---- found with a real model: OpenAI refuses a whole request when one tool's shape is not strict ----

def not_strict(shape, where="/"):
    """Where a tool's arguments break the rules the strictest model sets: every object closed, every property required."""
    wrong = []

    if shape.get("type") == "object":
        if shape.get("additionalProperties") is not False:
            wrong.append(f"{where}: additionalProperties must be false")

        if sorted(shape.get("required") or []) != sorted(shape.get("properties") or {}):
            wrong.append(f"{where}: every property must be required")

        for name, inner in (shape.get("properties") or {}).items():
            wrong += not_strict(inner, f"{where}{name}/")

    if shape.get("type") == "array" and isinstance(shape.get("items"), dict):
        wrong += not_strict(shape["items"], f"{where}items/")

    return wrong


def test_every_tool_an_agent_is_given_has_the_strict_shape_whatever_provider_it_is_for(session, project):
    from app.runtime import mcp, workflows
    from app.tools.catalog import build_tools

    class Row:
        name = "server"

    class Server:
        def listed(self):
            return [{"name": "anything", "inputSchema": {"type": "object", "properties": {"loose": {"type": "string"}}}}]

    given = [*code_notes.tools(session.get_bind(), project.id, "Luna", None), workflows.proposal_tool(lambda *args, **kwargs: None), *mcp.offered(Row(), Server())]
    given += build_tools(None)

    assert len(given) > 8
    assert {tool.name: not_strict(tool.parameters) for tool in given if not_strict(tool.parameters)} == {}


def test_a_tool_written_loosely_is_closed_up_as_it_is_made_and_a_strict_one_is_left_alone():
    from app.runtime.types import Tool, closed

    loose = {"type": "object", "properties": {"path": {"type": "string"}, "line": {"type": "integer"}, "mode": {"type": "string", "enum": ["a", "b"]}, "where": {"type": "object", "properties": {"x": {"type": "number"}}}, "many": {"type": "array", "items": {"type": "object", "properties": {"n": {"type": "integer"}}}}}, "required": ["path"]}
    made = Tool(name="t", description="d", parameters=loose, function=lambda **given: given).parameters

    assert not_strict(made) == [] and made["required"] == ["path", "line", "mode", "where", "many"]
    assert made["properties"]["path"] == {"type": "string"} and made["properties"]["line"]["type"] == ["integer", "null"]
    assert made["properties"]["mode"]["enum"] == ["a", "b", None]
    assert loose["required"] == ["path"]  # what it was made from is not changed under whoever wrote it

    strict = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}

    assert closed(strict) == strict
    assert closed({"type": "object", "properties": {}}) == {"type": "object", "properties": {}, "required": [], "additionalProperties": False}


def test_a_comment_on_one_line_is_made_with_the_last_line_left_as_nothing(session, project, folder):
    comment = next(tool for tool in code_notes.tools(session.get_bind(), project.id, "Luna", None) if tool.name == "comment_on_code")

    assert comment.parameters["properties"]["end_line"]["type"] == ["integer", "null"] and "end_line" in comment.parameters["required"]
    assert "line 2." in comment.function(path="src/app.py", line=2, end_line=None, comment="Read this from a setting.")


def test_an_argument_left_out_and_one_given_as_null_are_the_same_to_a_tool():
    import asyncio

    from app.runtime.loop import check_arguments, execute
    from app.runtime.types import Tool

    tool = Tool(name="t", description="d", parameters={"type": "object", "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["path"]}, function=lambda path, limit=50: f"{path} {limit}")

    assert check_arguments(tool, {"path": "a"}) is None and check_arguments(tool, {"path": "a", "limit": None}) is None  # as one model sends it, and as another does
    assert check_arguments(tool, {"limit": 3}) == "'path' is a required property" and check_arguments(tool, {"path": "a", "more": 1}) is not None
    assert asyncio.run(execute(tool, {"path": "a"})) == "a 50" and asyncio.run(execute(tool, {"path": "a", "limit": None})) == "a 50"
    assert asyncio.run(execute(tool, {"path": "a", "limit": 3})) == "a 3"
