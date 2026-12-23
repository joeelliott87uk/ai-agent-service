import json
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.runtime import folders, servers, terminals
from app.tools import file_tools
from main import app

pytestmark = pytest.mark.skipif(terminals.WINDOWS, reason="these run real commands the way Linux and macOS do")


@pytest.fixture(autouse=True)
def nothing_left_running():
    servers.running.clear()
    servers.checked.clear()

    yield

    terminals.close_all()
    servers.running.clear()


@pytest.fixture
def client(tmp_path, session, monkeypatch):
    place = tmp_path / "app" / "workspace"
    place.mkdir(parents=True)
    monkeypatch.setattr(file_tools, "WORKSPACE", place)
    monkeypatch.setattr(folders, "APP", place.parent)
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


@pytest.fixture
def folder(tmp_path):
    place = tmp_path / "work" / "shop"
    place.mkdir(parents=True)

    return place


def opened(client, folder):
    return client.post("/projects", json={"path": str(folder)}).json()


def node(folder, scripts, uses=None, lock=None):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "package.json").write_text(json.dumps({"scripts": scripts, "dependencies": uses or {}}), encoding="utf-8")

    if lock:
        (folder / lock).write_text("", encoding="utf-8")


def by_key(found):
    return {server["key"]: server for server in found}


def wait_for(look, seconds=8):
    until = time.monotonic() + seconds

    while time.monotonic() < until:
        found = look()

        if found:
            return found

        time.sleep(0.05)

    raise AssertionError("it never happened")


def test_a_project_with_nothing_to_run_has_no_servers(client, folder):
    (folder / "notes.md").write_text("# notes\n", encoding="utf-8")

    assert client.get(f"/projects/{opened(client, folder)['id']}/servers").json() == []


def test_servers_are_found_by_their_files_in_the_project_and_the_folders_under_it(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    monkeypatch.setattr(servers, "can_import", lambda python, modules: False)
    node(folder / "frontend", {"dev": "vite", "build": "vite build"}, {"react": "19", "vite": "6"})
    node(folder / "docs", {"build": "x"})  # nothing in it starts a server
    node(folder / "node_modules" / "left-pad", {"start": "x"})  # other people's packages are not looked in
    (folder / "backend").mkdir()
    (folder / "backend" / "main.py").write_text("from fastapi import FastAPI\n\napi = FastAPI()\n", encoding="utf-8")
    (folder / "backend" / "requirements.txt").write_text("fastapi\nuvicorn\n", encoding="utf-8")

    found = by_key(client.get(f"/projects/{opened(client, folder)['id']}/servers").json())

    assert set(found) == {"React:frontend", "FastAPI:backend"}

    react, api = found["React:frontend"], found["FastAPI:backend"]

    assert (react["command"], react["folder"], react["state"], react["light"], react["ready"]) == ("npm run dev", "frontend", "stopped", "amber", False)
    assert react["needs"] == [{"name": "npm is installed", "met": True, "fix": None}, {"name": "Its packages are installed", "met": False, "fix": "npm install"}]
    assert api["command"] == "python -m uvicorn main:api --reload --port {port}"  # the port is chosen when it starts
    assert api["needs"][1] == {"name": "Its packages are installed", "met": False, "fix": "python -m pip install -r requirements.txt"}


@pytest.mark.parametrize("lock, script, uses, command, name", [
    ("pnpm-lock.yaml", "start", {"next": "15"}, "pnpm run start", "Next.js"),
    ("yarn.lock", "serve", {"vue": "3"}, "yarn run serve", "Vue"),
    (None, "dev", {"something-new": "1"}, "npm run dev", "Node"),
])
def test_a_javascript_server_is_started_the_way_its_project_does_it(client, folder, lock, script, uses, command, name):
    node(folder, {script: "x"}, uses, lock)

    found = client.get(f"/projects/{opened(client, folder)['id']}/servers").json()

    assert [(server["name"], server["command"], server["folder"]) for server in found] == [(name, command, "")]


def test_the_light_is_red_when_what_it_needs_is_not_on_this_computer(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: None)
    node(folder, {"dev": "vite"}, {"vite": "6"})
    (folder / "node_modules").mkdir()

    server = client.get(f"/projects/{opened(client, folder)['id']}/servers").json()[0]

    assert (server["light"], server["ready"]) == ("red", False)
    assert server["needs"][0] == {"name": "npm is installed", "met": False, "fix": None}


@pytest.mark.parametrize("has_them", [True, False])
def test_a_python_server_uses_the_projects_own_python_and_is_asked_what_it_has(client, folder, has_them):
    kept = folder / ".venv" / "bin"
    kept.mkdir(parents=True)
    (kept / "python").write_text(f"#!/bin/sh\necho \"$@\" > {folder}/asked\nexit {0 if has_them else 1}\n", encoding="utf-8")  # stands in for the project's Python
    (kept / "python").chmod(0o755)
    (folder / "api").mkdir()
    (folder / "api" / "app.py").write_text("import flask\napp = Flask(__name__)\n", encoding="utf-8")
    (folder / "api" / "main.py").write_text("print('not a server')\n", encoding="utf-8")

    server = client.get(f"/projects/{opened(client, folder)['id']}/servers").json()[0]

    assert (server["key"], server["command"]) == ("Flask:api", "../.venv/bin/python -m flask --app app:app run --debug --port {port}")
    assert (folder / "asked").read_text() == "-c import flask\n"  # asked of that Python, not guessed
    assert server["needs"] == [
        {"name": "Python is installed", "met": True, "fix": None},
        {"name": "Its packages are installed", "met": has_them, "fix": None if has_them else "../.venv/bin/python -m pip install flask"},
    ]
    assert server["light"] == ("green" if has_them else "amber")


def test_a_server_that_is_not_ready_is_not_started(client, folder):
    node(folder, {"dev": "vite"}, {"vite": "6"})
    path = f"/projects/{opened(client, folder)['id']}/servers"
    started = client.post(f"{path}/start", json={"key": "Node:"})

    assert started.status_code == 422 and "not ready to start" in started.json()["detail"]
    assert client.post(f"{path}/start", json={"key": "nothing"}).status_code == 404


def test_the_owners_own_server_runs_in_a_terminal_and_its_address_is_read_from_what_it_prints(client, folder):
    (folder / "site").mkdir()
    project = opened(client, folder)
    path = f"/projects/{project['id']}/servers"
    own = [{"name": "Site", "folder": "site", "command": "pwd; echo '  Local:   \x1b[36mhttp://0.0.0.0:4173/\x1b[0m'; sleep 60"}]

    assert client.put(f"{path}/own", json={"servers": [{**own[0], "folder": "../elsewhere"}]}).status_code == 422
    assert client.put(f"{path}/own", json={"servers": [{**own[0], "command": "  "}]}).status_code == 422

    listed = client.put(f"{path}/own", json={"servers": own}).json()

    assert [(server["key"], server["own"], server["light"], server["state"]) for server in listed] == [("own:0", True, "green", "stopped")]

    terminal = client.post(f"{path}/start", json={"key": "own:0"}).json()

    assert (terminal["name"], terminal["kept"]) == ("Site (site)", True)

    running = wait_for(lambda: next((server for server in client.get(path).json() if server["address"]), None))

    assert (running["state"], running["address"], running["terminal"]) == ("running", "http://localhost:4173/", terminal["id"])
    assert str(folder / "site") in terminals.find(uuid.UUID(project["id"]), terminal["id"]).text()  # it ran in its own folder

    again = client.post(f"{path}/start", json={"key": "own:0"}).json()  # starting it again restarts it

    assert again["id"] != terminal["id"]
    assert [found["id"] for found in client.get(f"/projects/{project['id']}/terminals").json()["terminals"]] == [again["id"]]
    assert client.post(f"{path}/stop", json={"key": "own:0"}).status_code == 204
    assert client.get(path).json()[0]["state"] == "stopped" and terminals.open_terminals == {}


def test_a_server_that_stopped_with_an_error_shows_red_and_can_still_be_read(client, folder):
    project = opened(client, folder)
    path = f"/projects/{project['id']}/servers"
    client.put(f"{path}/own", json={"servers": [{"name": "Broken", "folder": "", "command": "echo port in use; exit 3"}]})
    terminal = client.post(f"{path}/start", json={"key": "own:0"}).json()

    ended = wait_for(lambda: next((server for server in client.get(path).json() if server["state"] == "ended"), None))

    assert (ended["light"], ended["code"], ended["address"]) == ("red", 3, None)
    assert client.get(f"/projects/{project['id']}/terminals").json()["terminals"][0] == {**terminal, "ended": True}  # kept, so what it said can be read
    assert "port in use" in terminals.find(uuid.UUID(project["id"]), terminal["id"]).text()


def test_what_a_server_needs_is_put_right_with_one_press(client, folder, monkeypatch):
    monkeypatch.setattr(servers, "NODE_MANAGERS", (("made.lock", "mkdir"),))  # stands in for a package manager: "mkdir install" makes a folder
    node(folder, {"dev": "x"}, {"vite": "6"}, lock="made.lock")
    path = f"/projects/{opened(client, folder)['id']}/servers"
    before = client.get(path).json()[0]

    assert (before["light"], before["needs"][1]["fix"]) == ("amber", "mkdir install")
    assert client.post(f"{path}/fix", json={"key": before["key"], "need": "mkdir is installed"}).status_code == 422  # nothing to put right there

    terminal = client.post(f"{path}/fix", json={"key": before["key"], "need": "Its packages are installed"}).json()

    assert terminal["name"] == "Setting up Node"

    wait_for(lambda: (folder / "install").is_dir())  # the command ran, in the server's folder


def test_each_started_server_gets_a_port_that_is_free(client, folder):
    project = opened(client, folder)
    path = f"/projects/{project['id']}/servers"
    client.put(f"{path}/own", json={"servers": [{"name": "Api", "folder": "", "command": "echo serving on http://127.0.0.1:{port}; sleep 60"}]})
    client.post(f"{path}/start", json={"key": "own:0"})

    address = wait_for(lambda: client.get(path).json()[0]["address"])

    assert 1024 < int(address.rsplit(":", 1)[1]) < 65536


def test_a_page_of_another_site_cannot_start_a_server(client, folder):
    path = f"/projects/{opened(client, folder)['id']}/servers"

    assert client.get(path, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert client.put(f"{path}/own", json={"servers": []}, headers={"Origin": "https://elsewhere.example"}).status_code == 403
