import asyncio
import base64
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.api import terminals as api
from app.persistence.database import get_session
from app.persistence.models import User
from app.runtime import folders, terminals
from app.tools import file_tools
from main import app

pytestmark = pytest.mark.skipif(terminals.WINDOWS, reason="these start a real shell the way Linux and macOS do")


@pytest.fixture(autouse=True)
def nothing_left_running():
    yield

    terminals.close_all()


@pytest.fixture
def client(tmp_path, session, monkeypatch):
    place = tmp_path / "app" / "workspace"
    place.mkdir(parents=True)
    monkeypatch.setattr(file_tools, "WORKSPACE", place)
    monkeypatch.setattr(folders, "APP", place.parent)
    monkeypatch.setenv("SHELL", "/bin/sh")
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


@pytest.fixture
def project(client, tmp_path):
    folder = tmp_path / "work" / "lab"
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("hello\n", encoding="utf-8")

    return client.post("/projects", json={"path": str(folder)}).json()


def printed(client, project, terminal, wanted, seconds=5):
    """Everything the terminal has printed, once it holds what is waited for."""
    found = terminals.find(__import__("uuid").UUID(project["id"]), terminal["id"])
    until = time.monotonic() + seconds

    while time.monotonic() < until:
        text = bytes(found.kept).decode("utf-8", "replace")

        if wanted in text:
            return text

        time.sleep(0.02)

    raise AssertionError(f"{wanted!r} was never printed. This was: {bytes(found.kept)!r}")


def test_a_terminal_is_a_real_shell_in_the_projects_folder(client, project):
    path = f"/projects/{project['id']}/terminals"
    terminal = client.post(path, json={"cols": 100, "rows": 30})

    assert terminal.status_code == 201 and terminal.json()["name"] == "sh" and terminal.json()["number"] == 1

    terminal = terminal.json()

    assert client.post(f"{path}/{terminal['id']}/input", json={"data": "pwd; cat notes.txt; stty size\n"}).status_code == 204

    text = printed(client, project, terminal, "30 100")

    assert project["path"] in text and "hello" in text  # it started in the project, at the size the page asked for
    assert client.get(path).json()["terminals"] == [terminal] and "sh" in client.get(path).json()["shells"]


def test_it_is_told_when_the_panel_changes_size(client, project):
    path = f"/projects/{project['id']}/terminals"
    terminal = client.post(path, json={}).json()

    assert client.post(f"{path}/{terminal['id']}/size", json={"cols": 132, "rows": 43}).status_code == 204

    client.post(f"{path}/{terminal['id']}/input", json={"data": "stty size\n"})

    assert "43 132" in printed(client, project, terminal, "43 132")
    assert client.post(f"{path}/{terminal['id']}/size", json={"cols": 1, "rows": 43}).status_code == 422


def test_the_services_own_secrets_are_not_handed_to_the_shell(client, project, tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("OPENAI_API_KEY=from-the-env-file\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "from-the-env-file")
    monkeypatch.setenv("ORDINARY", "kept")
    path = f"/projects/{project['id']}/terminals"
    terminal = client.post(path, json={}).json()

    client.post(f"{path}/{terminal['id']}/input", json={"data": "echo key=[$OPENAI_API_KEY] other=[$ORDINARY]\n"})

    assert "key=[] other=[kept]" in printed(client, project, terminal, "other=[kept]")


def test_closing_a_terminal_ends_what_was_running_in_it(client, project):
    path = f"/projects/{project['id']}/terminals"
    terminal = client.post(path, json={}).json()

    client.post(f"{path}/{terminal['id']}/input", json={"data": "sleep 300 & echo started=$!\n"})

    pid = int(printed(client, project, terminal, "started=").split("started=")[-1].split()[0])

    assert client.delete(f"{path}/{terminal['id']}").status_code == 204
    assert client.get(path).json()["terminals"] == []
    assert client.post(f"{path}/{terminal['id']}/input", json={"data": "x"}).status_code == 404

    until = time.monotonic() + 3

    while time.monotonic() < until:
        try:
            if open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] == "Z":  # ended, and only waiting to be collected
                return
        except FileNotFoundError:
            return

        time.sleep(0.05)

    raise AssertionError("what the terminal started was still running after it was closed")


def test_closing_the_project_closes_its_terminals(client, project):
    path = f"/projects/{project['id']}"
    client.post(f"{path}/terminals", json={})
    client.post(f"{path}/terminals", json={})

    assert [terminal["number"] for terminal in client.get(f"{path}/terminals").json()["terminals"]] == [1, 2]
    assert client.delete(path).status_code == 204 and terminals.open_terminals == {}


def test_only_so_many_run_at_once_and_only_shells_that_are_here(client, project, monkeypatch):
    path = f"/projects/{project['id']}/terminals"
    monkeypatch.setattr(terminals, "MOST", 2)

    assert client.post(path, json={"shell": "no-such-shell"}).status_code == 422
    assert [client.post(path, json={}).status_code for _ in range(3)] == [201, 201, 422]
    assert "2 terminals are open" in client.post(path, json={}).json()["detail"]


def test_the_owner_can_add_shells_of_their_own(client, project, monkeypatch):
    monkeypatch.setenv("TERMINAL_SHELLS", "Plain=sh -i; Missing=no-such-program --flag")
    path = f"/projects/{project['id']}/terminals"

    assert client.get(path).json()["shells"][0] == "Plain" and "Missing" not in client.get(path).json()["shells"]
    assert client.post(path, json={"shell": "Plain"}).json()["name"] == "Plain"


def test_a_page_of_another_site_cannot_reach_a_terminal(client, project):
    path = f"/projects/{project['id']}/terminals"

    assert client.post(path, json={}, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert client.get(path, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert client.post(path, json={}, headers={"Origin": "http://testserver"}).status_code == 201  # this app's own page


def test_with_sign_in_on_a_terminal_is_only_its_projects_owners(client, project, session, monkeypatch):
    from app.auth.sessions import COOKIE, start_session
    from app.persistence.models import Project

    terminal = client.post(f"/projects/{project['id']}/terminals", json={}).json()
    joe, sam = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([joe, sam])
    session.commit()
    session.get(Project, __import__("uuid").UUID(project["id"])).owner_id = joe.id
    session.commit()
    monkeypatch.setenv("AUTH", "on")
    path = f"/projects/{project['id']}/terminals/{terminal['id']}"

    def as_user(user):
        made = TestClient(app)

        if user is not None:
            made.cookies.set(COOKIE, start_session(session, user))

        return made

    assert as_user(None).post(f"{path}/input", json={"data": "x"}).status_code == 401
    assert as_user(sam).post(f"{path}/input", json={"data": "x"}).status_code == 404
    assert as_user(sam).get(f"{path}/stream").status_code == 404
    assert as_user(joe).post(f"{path}/input", json={"data": "echo mine\n"}).status_code == 204


class Printing:
    """Stands in for a terminal: what it has printed, and whether its shell has ended."""

    def __init__(self, text=b""):
        self.real = terminals.Terminal.__new__(terminals.Terminal)
        self.real.kept, self.real.begins, self.real.ended, self.real.code = bytearray(text), 0, False, None
        self.real.lock = __import__("threading").Lock()


def messages(terminal, after, script):
    """Follows a terminal's stream for one look per step of the script, running each step before its look."""
    steps = iter(script)

    async def gone():
        step = next(steps, None)

        if step is None:
            return True

        step()

        return False

    async def collect():
        return [json.loads(message[len("data: "):]) async for message in api.follow(terminal, after, gone, look=0) if message.startswith("data: ")]

    return asyncio.run(collect())


def test_the_page_is_sent_what_is_printed_as_it_is_printed_and_told_when_the_shell_ends(client):
    shell = Printing(b"one ").real

    def more():
        shell.kept += b"two"

    def end():
        shell.ended, shell.code = True, 0

    sent = messages(shell, 0, [lambda: None, more, end, lambda: None])

    assert [(base64.b64decode(message["data"]), message["at"]) for message in sent[:-1]] == [(b"one ", 4), (b"two", 7)]
    assert sent[-1] == {"ended": True, "code": 0}


def test_a_page_that_comes_back_carries_on_from_where_it_was_and_misses_nothing(client, monkeypatch):
    shell = Printing(b"0123456789").real

    assert base64.b64decode(messages(shell, 6, [lambda: None])[0]["data"]) == b"6789"

    monkeypatch.setattr(terminals, "KEPT_BYTES", 4)  # only the last of it is kept
    shell.begins, shell.kept = 6, bytearray(b"6789")

    assert messages(shell, 2, [lambda: None])[0] == {"at": 10, "data": base64.b64encode(b"6789").decode()}  # what it asked for has gone, so it gets what is kept
    assert messages(shell, 10, [lambda: None]) == []  # nothing new
