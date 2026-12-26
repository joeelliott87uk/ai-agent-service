import json
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Project
from app.runtime import run_commands as runs, terminals
from main import app

pytestmark = pytest.mark.skipif(terminals.WINDOWS, reason="these run real commands the way Linux and macOS do")


@pytest.fixture(autouse=True)
def nothing_left_running():
    yield

    terminals.close_all()
    runs.last.clear()


@pytest.fixture
def project(tmp_path, session, monkeypatch):
    folder = tmp_path / "shop"
    (folder / "web").mkdir(parents=True)
    (folder / "main.py").write_text('print("ran main")\n', encoding="utf-8")
    (folder / "tools").mkdir()
    (folder / "tools" / "say hello.py").write_text('import os\nprint("hello from", os.path.basename(os.getcwd()))\n', encoding="utf-8")
    (folder / "web" / "package.json").write_text(json.dumps({"scripts": {"dev": "vite", "build": "vite build", "bad name; rm": "x"}}), encoding="utf-8")
    (folder / "notes.md").write_text("notes\n", encoding="utf-8")
    monkeypatch.setattr(runs, "own_python", lambda folder, top, run_from=None: (sys.executable, sys.executable))

    row = Project(name="shop", path=str(folder))
    session.add(row)
    session.commit()

    return row


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


def printed(project, terminal, wanted, seconds=10):
    found = terminals.find(project.id, terminal["id"])
    until = time.monotonic() + seconds

    while time.monotonic() < until:
        if wanted in found.text():
            return found.text()

        time.sleep(0.02)

    raise AssertionError(f"{wanted!r} was never printed. This was: {found.text()!r}")


def test_the_commands_offered_are_found_by_the_projects_files(client, project):
    found = client.get(f"/projects/{project.id}/runs").json()

    assert [(command["key"], command["command"], command["folder"]) for command in found["commands"]] == [
        ("main.py:", f"{sys.executable} main.py", ""), ("dev:web", "npm run dev", "web"), ("build:web", "npm run build", "web"),  # a script whose name is not a plain one is left out
    ]
    assert ".py" in found["files"] and ".ts" in found["files"]


def test_a_file_is_run_by_its_kind_from_the_top_of_the_project_and_again_in_the_same_place(client, project):
    first = client.post(f"/projects/{project.id}/runs/file", json={"path": "tools/say hello.py"}).json()

    assert first["name"] == "Run say hello.py" and "hello from shop" in printed(project, first, "hello from")

    again = client.post(f"/projects/{project.id}/runs/file", json={"path": "tools\\say hello.py"}).json()

    printed(project, again, "hello from")
    assert [terminal.id for terminal in terminals.of(project.id)] == [again["id"]]  # the first one's terminal was closed for it


@pytest.mark.parametrize("path, why", [
    ("notes.md", "no way set up to run a file whose name ends in .md"),
    ("../outside.py", "not in the project"),
    ("missing.py", "not in the project"),
])
def test_a_file_that_cannot_be_run_is_refused_with_why(client, project, path, why):
    answer = client.post(f"/projects/{project.id}/runs/file", json={"path": path})

    assert answer.status_code == 422 and why in answer.json()["detail"]


def test_a_file_whose_name_a_command_line_would_misread_is_not_run(client, project, tmp_path):
    (tmp_path / "shop" / "a$(touch owned).py").write_text("print(1)\n", encoding="utf-8")

    answer = client.post(f"/projects/{project.id}/runs/file", json={"path": "a$(touch owned).py"})

    assert answer.status_code == 422 and "a command line would read as something else" in answer.json()["detail"]
    assert not (tmp_path / "shop" / "owned").exists()


def test_the_owner_keeps_commands_of_their_own_and_runs_one_in_its_folder(client, project):
    saved = client.put(f"/projects/{project.id}/runs/own", json={"commands": [{"name": "Where", "folder": "web", "command": "pwd && echo done"}]}).json()

    assert saved["commands"][-1] == {"key": "own:0", "own": True, "name": "Where", "folder": "web", "command": "pwd && echo done"}

    started = client.post(f"/projects/{project.id}/runs/start", json={"key": "own:0"}).json()

    assert started["name"] == "Where (web)" and "/shop/web" in printed(project, started, "done")
    assert client.post(f"/projects/{project.id}/runs/start", json={"key": "nothing:"}).status_code == 404
    assert "not a folder in the project" in client.put(f"/projects/{project.id}/runs/own", json={"commands": [{"name": "Out", "folder": "../..", "command": "ls"}]}).json()["detail"]
    assert client.put(f"/projects/{project.id}/runs/own", json={"commands": [{"name": " ", "folder": "", "command": "ls"}]}).status_code == 422
