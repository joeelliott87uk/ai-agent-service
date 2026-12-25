import json
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Project
from app.runtime import folders, servers, terminals
from app.tools import file_tools
from main import app

pytestmark = pytest.mark.skipif(terminals.WINDOWS, reason="these run real commands the way Linux and macOS do")


@pytest.fixture(autouse=True)
def nothing_left_running():
    servers.running.clear()
    servers.checked.clear()
    servers.proved.clear()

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


def installed(folder, name, programs=None, runnable=("",)):
    """Puts a package in a project's node_modules, with the programs it gives, each under the endings it can be started by."""
    home = folder / "node_modules" / name
    home.mkdir(parents=True, exist_ok=True)
    (home / "package.json").write_text(json.dumps({"name": name, **({"bin": programs} if programs else {})}), encoding="utf-8")
    (folder / "node_modules" / ".bin").mkdir(exist_ok=True)

    for program in ([name] if isinstance(programs, str) else programs or []):
        for ending in runnable:
            (folder / "node_modules" / ".bin" / f"{program}{ending}").write_text("", encoding="utf-8")


def packages_of(client, folder):
    return client.get(f"/projects/{opened(client, folder)['id']}/servers").json()[0]["needs"][1]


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
    assert api["needs"][1]["name"].startswith("Its packages are installed")  # which ones are missing depends on the computer the test runs on
    assert (api["needs"][1]["met"], api["needs"][1]["fix"]) == (False, "python -m pip install -r requirements.txt")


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


# Whether a Node project's packages can be used, not only whether their folder is there.

def test_node_packages_count_as_installed_when_each_is_there_and_the_script_can_start(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    node(folder, {"dev": "vite --host"}, {"react": "19", "vite": "6"})
    installed(folder, "react")
    installed(folder, "vite", {"vite": "bin/vite.js"})

    assert packages_of(client, folder) == {"name": "Its packages are installed", "met": True, "fix": None}


def test_an_empty_packages_folder_is_not_installed_packages(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    node(folder, {"dev": "vite"}, {"react": "19", "vite": "6"})
    installed(folder, "react")  # one of the two it names

    assert packages_of(client, folder) == {"name": "Its packages are installed", "met": False, "fix": "npm install"}


def test_packages_installed_on_another_system_are_not_usable_here(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    monkeypatch.setattr(servers, "PROGRAM_ENDINGS", (".cmd", ".exe", ".ps1", ".bat"))  # as on Windows
    node(folder, {"dev": "vite"}, {"vite": "6"})
    installed(folder, "vite", {"vite": "bin/vite.js"})  # all there, as a container leaves it: the program has no ending Windows can start

    server = client.get(f"/projects/{opened(client, folder)['id']}/servers").json()[0]

    assert server["needs"][1] == {"name": "Its packages are installed", "met": False, "fix": "npm install"} and server["light"] == "amber"

    installed(folder, "vite", {"vite": "bin/vite.js"}, runnable=(".cmd",))  # installed again on this computer
    servers.checked.clear()

    assert packages_of(client, folder)["met"] is True


def test_a_script_that_starts_with_a_program_of_the_computer_only_needs_its_packages_there(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    node(folder, {"start": "node server.js"}, {"express": "5", "left-pad": "1"})
    installed(folder, "express")
    installed(folder, "left-pad", "cli.js")  # gives a program of its own name, which the script does not use

    assert packages_of(client, folder)["met"] is True


def test_a_project_that_names_no_packages_needs_none(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    node(folder, {"start": "node server.js"})

    assert packages_of(client, folder)["met"] is True


# How an address on this computer answers, for the live view to say why it shows nothing.

@pytest.fixture
def page():
    """A small server on this computer whose answer a test sets: (status, headers)."""
    import http.server
    import threading

    answer = {"status": 200, "headers": {}}

    class Answers(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(answer["status"])

            for name, value in answer["headers"].items():
                self.send_header(name, value)

            self.end_headers()
            self.wfile.write(b"hello")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Answers)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    yield f"http://127.0.0.1:{server.server_port}", answer

    server.shutdown()
    server.server_close()


def test_a_page_that_answers_can_be_shown(page):
    address, _ = page

    assert servers.answering(address) == {"answers": True, "status": 200, "shows_inside": True}
    assert servers.answering(address.replace("127.0.0.1", "localhost") + "/docs")["answers"] is True


def test_an_address_nothing_listens_at_does_not_answer():
    assert servers.answering(f"http://127.0.0.1:{servers.free_port()}", seconds=1) == {"answers": False, "status": None, "shows_inside": False}


@pytest.mark.parametrize("headers", [{"X-Frame-Options": "DENY"}, {"X-Frame-Options": "SameOrigin"}, {"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'"}])
def test_a_page_that_forbids_being_shown_inside_another_says_so(page, headers):
    address, answer = page
    answer["headers"] = headers

    assert servers.answering(address) == {"answers": True, "status": 200, "shows_inside": False}


def test_an_error_is_still_an_answer_and_a_page_is_not_followed_elsewhere(page):
    address, answer = page
    answer["status"] = 404

    assert servers.answering(address) == {"answers": True, "status": 404, "shows_inside": True}

    answer["status"], answer["headers"] = 302, {"Location": "http://example.com/"}

    assert servers.answering(address)["status"] == 302  # it is told where it was sent, and does not go


def test_only_an_address_on_this_computer_is_looked_at(client, folder):
    project = opened(client, folder)["id"]

    for address in ("http://example.com/", "https://10.0.0.5:8000", "file:///etc/passwd", "http://127.0.0.1.example.com/", "http://localhost@example.com/", "http://example.com/?http://localhost", "not an address"):
        assert client.get(f"/projects/{project}/servers/answering", params={"address": address}).status_code == 422, address

    assert client.get(f"/projects/{project}/servers/answering", params={"address": f"http://127.0.0.1:{servers.free_port()}"}).json()["answers"] is False


# A Python server whose code imports its own folder by name.

def python_app(folder, imports):
    (folder / "backend").mkdir(parents=True, exist_ok=True)
    (folder / "backend" / "main.py").write_text(f"from fastapi import FastAPI\n{imports}\n\napp = FastAPI()\n", encoding="utf-8")


def test_a_server_that_imports_its_own_folder_by_name_is_started_from_the_folder_above(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    monkeypatch.setattr(servers, "can_import", lambda python, modules: True)
    python_app(folder, "from backend.config import settings")
    kept = folder / "backend" / ".venv" / "bin"
    kept.mkdir(parents=True)
    (kept / "python").write_text("", encoding="utf-8")

    server = client.get(f"/projects/{opened(client, folder)['id']}/servers").json()[0]

    assert (server["key"], server["folder"], server["runs_in"]) == ("FastAPI:backend", "backend", "")  # found in backend, run from the project
    assert server["command"] == "backend/.venv/bin/python -m uvicorn backend.main:app --reload --port {port}"  # its own Python, as seen from there


@pytest.mark.parametrize("imports", ["from config import settings", "import backends.config", "from .config import settings", "# from backend.config import settings is how it used to be"[2:].replace("from", "frm")])
def test_a_server_that_does_not_is_started_in_its_own_folder_as_before(client, folder, monkeypatch, imports):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    monkeypatch.setattr(servers, "can_import", lambda python, modules: True)
    python_app(folder, imports)

    server = client.get(f"/projects/{opened(client, folder)['id']}/servers").json()[0]

    assert "runs_in" not in server and server["command"] == "python -m uvicorn main:app --reload --port {port}"


def test_a_server_found_at_the_top_of_the_project_is_never_moved_above_it(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    monkeypatch.setattr(servers, "can_import", lambda python, modules: True)
    (folder / "main.py").write_text(f"from fastapi import FastAPI\nimport {folder.name}.config\napp = FastAPI()\n", encoding="utf-8")

    assert "runs_in" not in client.get(f"/projects/{opened(client, folder)['id']}/servers").json()[0]


def test_the_command_of_such_a_server_really_runs_in_the_folder_above(client, folder, monkeypatch):
    monkeypatch.setattr(servers.shutil, "which", lambda program: f"/usr/bin/{program}")
    monkeypatch.setattr(servers, "can_import", lambda python, modules: True)
    monkeypatch.setattr(servers, "PYTHON_KINDS", ({**servers.PYTHON_KINDS[0], "start": "pwd; echo {module}; sleep 30"},))  # stands in for the server: it says where it was run
    python_app(folder, "import backend.config")
    project = opened(client, folder)
    terminal = client.post(f"/projects/{project['id']}/servers/start", json={"key": "FastAPI:backend"}).json()

    said = wait_for(lambda: (lambda text: text if "backend.main" in text else None)(terminals.find(uuid.UUID(project["id"]), terminal["id"]).text()))

    assert f"{folder}\r\n" in said and f"{folder / 'backend'}" not in said


# A server that is running with nothing answering, and proving that servers start.

def test_a_server_that_runs_and_does_not_answer_shows_amber_not_green(client, folder):
    project = opened(client, folder)
    path = f"/projects/{project['id']}/servers"
    dead = servers.free_port()
    client.put(f"{path}/own", json={"servers": [{"name": "Api", "folder": "", "command": f"echo Uvicorn running on http://127.0.0.1:{dead}; sleep 60"}]})
    client.post(f"{path}/start", json={"key": "own:0"})

    found = wait_for(lambda: next((server for server in client.get(path).json() if server["address"]), None))

    assert (found["state"], found["answers"], found["light"]) == ("running", False, "amber")


def test_a_server_that_runs_and_answers_shows_green(client, folder, page):
    address, _ = page
    project = opened(client, folder)
    path = f"/projects/{project['id']}/servers"
    client.put(f"{path}/own", json={"servers": [{"name": "Site", "folder": "", "command": f"echo ready at {address}; sleep 60"}]})
    client.post(f"{path}/start", json={"key": "own:0"})

    found = wait_for(lambda: next((server for server in client.get(path).json() if server["address"]), None))

    assert (found["answers"], found["light"]) == (True, "green")


def test_proving_starts_each_server_says_which_answered_and_why_one_did_not_and_leaves_them_stopped(client, folder, page):
    address, _ = page
    project = opened(client, folder)
    path = f"/projects/{project['id']}/servers"
    (folder / "not-there").mkdir()
    client.put(f"{path}/own", json={"servers": [
        {"name": "Site", "folder": "", "command": f"echo ready at {address}; sleep 60"},
        {"name": "Api", "folder": "", "command": "echo Traceback; echo \"ModuleNotFoundError: No module named 'backend'\"; exit 1"},
        {"name": "Gone", "folder": "not-there", "command": "sleep 1"},
    ]})
    (folder / "not-there").rmdir()  # it was there when the server was added, and has gone since

    found = client.post(f"{path}/prove").json()

    assert [(proof["name"], proof["answered"]) for proof in found] == [("Site", True), ("Api", False), ("Gone (not-there)", False)]
    assert found[0]["address"] == address and found[0]["why"] is None
    assert found[1]["why"].endswith("ModuleNotFoundError: No module named 'backend'")  # what it printed last, where the reason is
    assert found[2]["why"] == "Not started: its folder is in the project is not so yet."

    after = client.get(path).json()

    assert [server["state"] for server in after] == ["stopped", "stopped", "stopped"] and terminals.open_terminals == {}
    assert [server["proof"]["answered"] for server in after] == [True, False, False]  # shown with each server from then on


def test_a_server_that_never_says_where_it_is_fails_its_proof_in_the_time_given(client, folder, session):
    project = opened(client, folder)
    client.put(f"/projects/{project['id']}/servers/own", json={"servers": [{"name": "Quiet", "folder": "", "command": "sleep 60"}]})

    found = servers.prove(session.get(Project, uuid.UUID(project["id"])), seconds=1, pause=0.1)

    assert found == [{"key": "own:0", "name": "Quiet", "answered": False, "address": None, "why": "It printed nothing in 1 seconds."}]


def test_a_new_project_has_its_servers_proved_once_its_set_up_has_finished(client, folder, session, page):
    address, _ = page
    project = opened(client, folder)
    client.put(f"/projects/{project['id']}/servers/own", json={"servers": [{"name": "Site", "folder": "", "command": f"echo ready at {address}; sleep 60"}]})
    made = session.get(Project, uuid.UUID(project["id"]))
    set_up = terminals.start(made, run="sleep 0.3", name="Setting up")

    servers.prove_once_set_up(made, set_up, pause=0.1).join(timeout=30)

    assert servers.proved[(made.id, "own:0")]["answered"] is True


def test_a_set_up_that_failed_is_not_followed_by_a_proof(client, folder, session):
    project = opened(client, folder)
    made = session.get(Project, uuid.UUID(project["id"]))
    set_up = terminals.start(made, run="exit 2", name="Setting up")

    servers.prove_once_set_up(made, set_up, pause=0.1).join(timeout=30)

    assert (made.id, "own:0") not in servers.proved and servers.proved == {}


# ---- found after phase 5 was tried on Windows ----

def test_an_address_named_localhost_is_tried_at_both_places_it_can_mean():
    assert servers.ways_to("http://localhost:5175/") == ["http://127.0.0.1:5175/", "http://[::1]:5175/"]
    assert servers.ways_to("http://127.0.0.1:8000/docs") == ["http://127.0.0.1:8000/docs"]


def test_a_server_that_listens_only_at_the_newer_localhost_is_still_found_answering():
    import http.server, socket, threading

    class Newer(http.server.ThreadingHTTPServer):
        address_family = socket.AF_INET6

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    try:
        served = Newer(("::1", 0), Page)  # the way Vite listens on Windows: at ::1 and not at 127.0.0.1
    except OSError:
        pytest.skip("this computer has no ::1")

    threading.Thread(target=served.serve_forever, daemon=True).start()

    try:
        assert servers.answering(f"http://localhost:{served.server_address[1]}/")["answers"] is True
    finally:
        served.shutdown()


def test_a_python_servers_own_listed_packages_must_all_be_there(tmp_path):
    import sys

    (tmp_path / "requirements.txt").write_text("fastapi>=0.1\nuvicorn[standard]\n# a comment\n-r other.txt\nnot-a-real-package-xyz==1.0  # needed\npytest\n", encoding="utf-8")

    assert servers.listed_packages(tmp_path / "requirements.txt") == ("fastapi", "uvicorn", "not-a-real-package-xyz", "pytest")
    assert servers.missing_packages(sys.executable, ("pytest", "not-a-real-package-xyz", "pydantic_settings_not_here")) == ("not-a-real-package-xyz", "pydantic_settings_not_here")
    assert servers.missing_packages(sys.executable, ()) == ()


def test_a_fastapi_project_missing_one_of_its_listed_packages_is_amber_and_says_which(tmp_path, monkeypatch):
    folder = tmp_path / "backend"
    folder.mkdir()
    (folder / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    (folder / "requirements.txt").write_text("fastapi\nuvicorn\nnot-a-real-package-xyz\n", encoding="utf-8")

    found = servers.python_server(folder, tmp_path)
    packages = found["needs"][1]

    assert packages["met"] is False and packages["name"] == "Its packages are installed (missing: not-a-real-package-xyz)"
    assert packages["fix"].endswith("-m pip install -r requirements.txt")

    monkeypatch.setattr(servers.store, "installer", lambda kind: "uv" if kind == "python" else None)
    (folder / ".venv" / "bin").mkdir(parents=True)
    (folder / ".venv" / "bin" / "python").write_text("", encoding="utf-8")

    # With the shared store, a project's own Python is filled from it. The computer's Python never is
    assert servers.python_server(folder, tmp_path)["needs"][1]["fix"].startswith("(uv pip install --python .venv/bin/python -r requirements.txt || ")
