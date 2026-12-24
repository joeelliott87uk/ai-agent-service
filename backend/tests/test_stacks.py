import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.runtime import folders, stacks, terminals, servers
from app.tools import file_tools
from main import app

pytestmark = pytest.mark.skipif(terminals.WINDOWS, reason="these run real commands the way Linux and macOS do")


@pytest.fixture(autouse=True)
def nothing_left_running(monkeypatch):
    monkeypatch.setattr(servers, "PROVE_NEW_PROJECTS", False)  # proving starts real servers, which has its own tests

    yield

    terminals.close_all()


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
def main_folder(tmp_path):
    place = tmp_path / "Programming"
    place.mkdir()

    return place


def printed(project, terminal, wanted, seconds=8):
    found = terminals.find(uuid.UUID(project["id"]), terminal["id"])
    until = time.monotonic() + seconds

    while time.monotonic() < until:
        if wanted in found.text():
            return found.text()

        time.sleep(0.02)

    raise AssertionError(f"{wanted!r} was never printed. This was: {found.text()!r}")


def test_the_stacks_are_offered_with_what_each_is_and_what_this_computer_lacks_for_it(client, monkeypatch):
    monkeypatch.setattr(stacks.shutil, "which", lambda program: None if program == "npm" else f"/usr/bin/{program}")

    offered = client.get("/stacks").json()
    by_name = {stack["name"]: stack for stack in offered["stacks"]}

    assert offered["home"] is None  # nothing has been opened or made yet, so there is nowhere to suggest
    assert {"React", "FastAPI", "React and FastAPI", "Empty"} <= set(by_name)
    assert by_name["React"]["missing"] == ["npm"] and by_name["React and FastAPI"]["missing"] == ["npm"] and by_name["FastAPI"]["missing"] == []
    assert all(stack["about"] for stack in offered["stacks"])


def test_a_new_project_is_a_new_folder_with_the_stacks_files_opened_and_being_set_up(client, main_folder, monkeypatch):
    monkeypatch.setitem(stacks.BUILT_IN[3], "steps", ("echo made with {python}", "echo then {venv}"))  # FastAPI, without the minutes its real set-up takes

    made = client.post("/projects/new", json={"name": "shop-api", "stack": "FastAPI", "where": str(main_folder)})
    project, terminal = made.json()["project"], made.json()["terminal"]
    folder = main_folder / "shop-api"

    assert made.status_code == 201 and (project["name"], project["path"]) == ("shop-api", str(folder))
    assert "app = FastAPI()" in (folder / "main.py").read_text() and (folder / "requirements.txt").read_text() == "fastapi\nuvicorn[standard]\n"
    assert (folder / ".git").is_dir()
    assert terminal["name"] == "Setting up FastAPI" and terminal["kept"] is True
    assert "then .venv/bin/python" in printed(project, terminal, "then .venv")  # every command ran, in order, in the new folder
    assert client.get("/stacks").json()["home"] == str(main_folder)  # the next one is offered the same place
    assert [found["key"] for found in client.get(f"/projects/{project['id']}/servers").json()] == ["FastAPI:"]  # and it is seen as a server straight away


def test_a_stack_made_of_others_puts_each_in_its_own_folder(client, main_folder, monkeypatch):
    monkeypatch.setitem(stacks.BUILT_IN[0], "steps", ("pwd",))
    monkeypatch.setitem(stacks.BUILT_IN[0], "needs", ())
    monkeypatch.setitem(stacks.BUILT_IN[3], "steps", ("pwd", "echo both done"))

    made = client.post("/projects/new", json={"name": "shop", "stack": "React and FastAPI", "where": str(main_folder), "git": False}).json()
    text = printed(made["project"], made["terminal"], "both done")

    assert f"{main_folder}/shop/frontend" in text and f"{main_folder}/shop/backend" in text
    assert (main_folder / "shop" / "backend" / "main.py").is_file() and not (main_folder / "shop" / ".git").exists()


def test_an_empty_project_has_nothing_to_set_up(client, main_folder):
    made = client.post("/projects/new", json={"name": "notes", "stack": "Empty", "where": str(main_folder), "git": False}).json()

    assert made["terminal"] is None and list((main_folder / "notes").iterdir()) == []


def test_the_owner_adds_stacks_of_their_own_and_starts_a_project_from_one(client, main_folder):
    assert client.put("/stacks/own", json={"stacks": [{"name": "Mine", "steps": ["a"]}, {"name": "Mine", "steps": ["b"]}]}).status_code == 422

    offered = client.put("/stacks/own", json={"stacks": [{"name": "Trainer", "steps": ["echo one > made.txt", "  ", "echo trained"]}]}).json()

    assert offered["stacks"][0] == {"name": "Trainer", "about": "One of your own.", "own": True, "steps": ["echo one > made.txt", "echo trained"], "missing": []}

    made = client.post("/projects/new", json={"name": "run-1", "stack": "Trainer", "where": str(main_folder)}).json()

    printed(made["project"], made["terminal"], "trained")

    assert (main_folder / "run-1" / "made.txt").read_text() == "one\n"


@pytest.mark.parametrize("name, stack, why", [
    ("a/b", "Empty", "cannot be the name of a folder"),
    ("..", "Empty", "cannot be the name of a folder"),
    ("taken", "Empty", "There is already a taken"),
    ("fine", "Nothing", "not one of the ones offered"),
])
def test_what_cannot_be_made_is_refused_and_leaves_nothing_behind(client, main_folder, name, stack, why):
    (main_folder / "taken").mkdir()
    before = sorted(entry.name for entry in main_folder.iterdir())

    refused = client.post("/projects/new", json={"name": name, "stack": stack, "where": str(main_folder)})

    assert refused.status_code == 422 and why in refused.json()["detail"]
    assert sorted(entry.name for entry in main_folder.iterdir()) == before and client.get("/projects").json() == []


def test_a_stack_whose_programs_are_missing_or_a_place_that_is_not_there_is_refused(client, main_folder, monkeypatch):
    assert "has to be there already" in client.post("/projects/new", json={"name": "x", "stack": "Empty", "where": str(main_folder / "nowhere")}).json()["detail"]

    monkeypatch.setattr(stacks.shutil, "which", lambda program: None)

    assert "needs npm, which is not on this computer" in client.post("/projects/new", json={"name": "x", "stack": "React", "where": str(main_folder)}).json()["detail"]
    assert not (main_folder / "x").exists()
