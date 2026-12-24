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
    terminals.noting["last"].clear()

    yield

    terminals.close_all()
    terminals.noting["last"].clear()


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


def test_the_shell_has_the_owners_keys_and_never_the_address_of_this_services_database(client, project, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "the-owners-key")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///the-services-own.db")
    path = f"/projects/{project['id']}/terminals"
    terminal = client.post(path, json={}).json()

    client.post(f"{path}/{terminal['id']}/input", json={"data": "echo key=[$OPENAI_API_KEY] data=[$DATABASE_URL]\n"})

    assert "key=[the-owners-key] data=[]" in printed(client, project, terminal, "data=[]")


def test_a_projects_own_env_file_is_given_to_its_terminals_the_way_an_editor_does(client, project, monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("DATABASE_URL", "sqlite:///the-services-own.db")
    (Path(project["path"]) / ".env").write_text("DATABASE_URL=postgresql://localhost/shop\nDEBUG=1\n", encoding="utf-8")
    path = f"/projects/{project['id']}/terminals"
    terminal = client.post(path, json={}).json()

    client.post(f"{path}/{terminal['id']}/input", json={"data": "echo data=[$DATABASE_URL] debug=[$DEBUG]\n"})

    assert "data=[postgresql://localhost/shop] debug=[1]" in printed(client, project, terminal, "debug=[1]")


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

    def __init__(self, text=b"", shown=0):
        self.real = terminals.Terminal.__new__(terminals.Terminal)
        self.real.kept, self.real.begins, self.real.ended, self.real.code = bytearray(text), 0, False, None
        self.real.shown_upto = shown  # how much of it a page has been sent before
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

    assert messages(shell, 2, [lambda: None])[0] == {"at": 10, "data": base64.b64encode(b"6789").decode(), "old": True}  # what it asked for has gone, so it gets what is kept
    assert messages(shell, 10, [lambda: None]) == []  # nothing new


def test_what_a_page_was_already_sent_is_marked_old_when_a_page_joins_again_and_what_is_new_is_not(client):
    shell = Printing(b"\x1b[casked at the start").real  # a shell asks its terminal what it is as it starts

    def more():
        shell.kept += b" and more"

    first = messages(shell, 0, [lambda: None])
    again = messages(shell, 0, [lambda: None, more, lambda: None])  # the page was reloaded, and the shell printed more meanwhile

    assert "old" not in first[0]  # the first page to see it answers it
    assert [(base64.b64decode(message["data"]), message.get("old", False)) for message in again] == [(b"\x1b[casked at the start", True), (b" and more", False)]


def test_a_message_never_mixes_old_output_with_new(client):
    shell = Printing(b"old part").real
    messages(shell, 0, [lambda: None])
    shell.kept += b", new part"  # printed while no page was looking

    sent = messages(shell, 0, [lambda: None, lambda: None])

    assert [(base64.b64decode(message["data"]), message.get("old", False)) for message in sent] == [(b"old part", True), (b", new part", False)]


def test_a_shell_put_back_after_a_restart_shows_what_the_earlier_one_printed_as_old(client):
    shell = Printing(b"from before now", shown=len(b"from before")).real  # as a terminal is made with what the earlier shell printed

    sent = messages(shell, 0, [lambda: None, lambda: None])

    assert [(base64.b64decode(message["data"]), message.get("old", False)) for message in sent] == [(b"from before", True), (b" now", False)]


def test_after_the_server_restarts_the_shells_that_were_open_are_put_back_with_what_they_had_printed(client, project):
    path = f"/projects/{project['id']}/terminals"
    first = client.post(path, json={}).json()
    client.post(path, json={})
    client.post(f"{path}/{first['id']}/input", json={"data": "echo before-the-restart\n"})
    printed(client, project, first, "before-the-restart\r\n")

    terminals.close_all()  # the server stops: every shell ends, and what was open is noted
    terminals.noting["last"].clear()  # and a new server knows nothing of the old one

    assert terminals.open_terminals == {}

    back = client.get(path).json()["terminals"]

    assert [(terminal["name"], terminal["number"]) for terminal in back] == [("sh", 1), ("sh", 2)] and back[0]["id"] != first["id"]

    text = terminals.find(__import__("uuid").UUID(project["id"]), back[0]["id"]).text()

    assert "before-the-restart" in text and "the server restarted" in text

    client.post(f"{path}/{back[0]['id']}/input", json={"data": "echo alive-again\n"})

    assert "alive-again" in printed(client, project, back[0], "alive-again\r\n")  # a real shell, not a picture of one
    assert len(client.get(path).json()["terminals"]) == 2  # put back once, not again each time they are asked for


def test_a_terminal_that_was_closed_or_a_server_that_was_running_is_not_put_back(client, project):
    path = f"/projects/{project['id']}/terminals"
    closed = client.post(path, json={}).json()
    client.delete(f"{path}/{closed['id']}")
    client.put(f"/projects/{project['id']}/servers/own", json={"servers": [{"name": "Site", "folder": "", "command": "sleep 60"}]})
    client.post(f"/projects/{project['id']}/servers/start", json={"key": "own:0"})

    terminals.close_all()
    terminals.noting["last"].clear()

    assert client.get(path).json()["terminals"] == []


def test_closing_a_project_forgets_what_was_noted_for_it(client, project):
    client.post(f"/projects/{project['id']}/terminals", json={})
    terminals.note_once()

    assert (terminals.notes() / f"{project['id']}.json").is_file()
    assert client.delete(f"/projects/{project['id']}").status_code == 204
    assert not (terminals.notes() / f"{project['id']}.json").exists()


def test_a_terminal_is_not_given_this_services_own_github_token_so_the_owners_own_sign_in_is_used(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "this-services-cut-down-token")
    monkeypatch.setenv("GH_TOKEN", "the-same")
    monkeypatch.setenv("OPENAI_API_KEY", "kept")

    given = terminals.clean_environment(tmp_path)

    assert "GITHUB_TOKEN" not in given and "GH_TOKEN" not in given and given["OPENAI_API_KEY"] == "kept"

    (tmp_path / ".env").write_text("GITHUB_TOKEN=the-projects-own\n", encoding="utf-8")

    assert terminals.clean_environment(tmp_path)["GITHUB_TOKEN"] == "the-projects-own"  # a project that sets its own still gets it
