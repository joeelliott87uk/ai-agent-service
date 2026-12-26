import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.runtime import folders, stacks, store, terminals, servers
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

    assert offered["stacks"][0] == {"name": "Trainer", "about": "One of your own.", "own": True, "steps": ["echo one > made.txt", "echo trained"], "missing": [], "packages": None, "listed": [], "extra": [], "parts": []}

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


def with_installers(monkeypatch, **found):
    monkeypatch.setattr(store, "installer", lambda kind: found.get(kind))


def test_without_the_shared_installers_a_stack_is_set_up_the_plain_way(monkeypatch):
    every = {stack["name"]: stack for stack in stacks.BUILT_IN}
    venv = store.words()["{venv}"]

    assert stacks.command_for(every["FastAPI"], every) == f"{store.words()['{python}']} -m venv .venv && {venv} -m pip install -r requirements.txt"
    assert stacks.command_for(every["React"], every).endswith("&& npm install")
    assert stacks.command_for(every["Next.js"], every).endswith("--yes --use-npm")


def test_with_them_packages_come_from_the_one_store_on_the_computer(monkeypatch):
    with_installers(monkeypatch, python="uv", node="pnpm")
    every = {stack["name"]: stack for stack in stacks.BUILT_IN}

    # The venv is made with pip in it, and a computer that is offline is served from the store alone
    assert stacks.command_for(every["FastAPI"], every) == "uv venv --seed --quiet .venv && (uv pip install -r requirements.txt || uv pip install -r requirements.txt --offline)"
    assert stacks.command_for(every["React"], every).endswith("&& pnpm install --prefer-offline")
    assert stacks.command_for(every["Next.js"], every).endswith("--yes --use-pnpm")
    assert stacks.command_for(every["React and FastAPI"], every, {"React": ["zustand"]}).count("pnpm add --prefer-offline zustand") == 1


def test_an_installer_kept_beside_this_apps_python_is_named_by_its_whole_path(tmp_path, monkeypatch):
    monkeypatch.undo()  # the real look, not the stand-in every other test has
    monkeypatch.setattr(store.shutil, "which", lambda program: None)
    monkeypatch.setattr(store, "beside_this_python", lambda program: str(tmp_path / "My Tools" / "uv"))

    assert store.installer("python") == f'"{tmp_path / "My Tools" / "uv"}"' and store.installer("node") is None
    assert [kind["shared"] for kind in store.status()] == [True, False]


def test_the_owner_adds_packages_that_go_into_every_new_project_of_a_stack(client, main_folder, monkeypatch):
    monkeypatch.setitem(stacks.BUILT_IN[3], "steps", ("echo set up",))
    monkeypatch.setitem(stacks.BUILT_IN[0], "steps", ("echo made",))
    monkeypatch.setitem(stacks.BUILT_IN[0], "needs", ())

    offered = client.put("/stacks/extra", json={"stack": "FastAPI", "packages": ["sqlalchemy", " pydantic-settings ", "", "sqlalchemy", "fastapi"]}).json()
    by_name = {stack["name"]: stack for stack in offered["stacks"]}

    assert by_name["FastAPI"]["extra"] == ["sqlalchemy", "pydantic-settings", "fastapi"] and by_name["FastAPI"]["listed"] == ["fastapi", "uvicorn[standard]"]
    assert by_name["FastAPI"]["packages"] == "python" and by_name["React"]["packages"] == "node" and by_name["React and FastAPI"]["parts"] == ["React", "FastAPI"]
    assert [kind["kind"] for kind in offered["store"]] == ["python", "node"]

    client.put("/stacks/extra", json={"stack": "React", "packages": ["zustand", "@tanstack/react-query"]})
    monkeypatch.setattr(stacks, "filled", lambda text: store.filled(text.replace("{node_add}", "echo adding")))  # said, not done: nothing is fetched in a test
    made = client.post("/projects/new", json={"name": "shop", "stack": "React and FastAPI", "where": str(main_folder), "git": False}).json()
    text = printed(made["project"], made["terminal"], "set up")

    # One that the stack lists already is not listed twice
    assert (main_folder / "shop" / "backend" / "requirements.txt").read_text() == "fastapi\nuvicorn[standard]\nsqlalchemy\npydantic-settings\n"
    assert "adding zustand @tanstack/react-query" in text

    assert client.put("/stacks/extra", json={"stack": "FastAPI", "packages": []}).json()["stacks"][3]["extra"] == []


@pytest.mark.parametrize("stack, packages, why", [
    ("FastAPI", ["requests; rm -rf ~"], "cannot be the name of a Python package"),
    ("React", ["left-pad && calc"], "cannot be the name of a Node package"),
    ("React", ["zustand>1"], "cannot be the name of a Node package"),
    ("Empty", ["requests"], "does not take packages"),
    ("Nothing", ["requests"], "does not take packages"),
])
def test_a_package_name_that_a_command_line_would_read_as_something_else_is_refused(client, stack, packages, why):
    answer = client.put("/stacks/extra", json={"stack": stack, "packages": packages})

    assert answer.status_code == 422 and why in answer.json()["detail"]


def test_getting_an_installer_says_why_when_it_cannot_be_had(client, monkeypatch):
    monkeypatch.setattr(store.subprocess, "run", lambda *args, **kwargs: type("Done", (), {"returncode": 1, "stdout": "", "stderr": "npm ERR! network\nnpm ERR! request failed"})())

    answer = client.post("/stacks/store/node")

    assert answer.status_code == 422 and answer.json()["detail"] == "pnpm could not be installed: npm ERR! request failed"
    assert client.post("/stacks/store/ruby").status_code == 422


def packaged(tmp_path, session):
    from app.persistence.models import Project

    folder = tmp_path / "shop"
    (folder / "web").mkdir(parents=True)
    (folder / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    (folder / "web" / "package.json").write_text('{"dependencies": {"react": "^19"}, "devDependencies": {"vite": "^6"}}', encoding="utf-8")
    (folder / "web" / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    row = Project(name="shop", path=str(folder))
    session.add(row)
    session.commit()

    return row


def test_a_project_that_already_exists_says_where_it_takes_packages_and_has_them_added(client, session, tmp_path, monkeypatch):
    project = packaged(tmp_path, session)
    ran = []
    monkeypatch.setattr(terminals, "start", lambda project, run=None, inside="", name="", **more: ran.append((run, inside, name)) or type("T", (), {"shown": lambda self: {"id": "t-1", "name": name}})())

    assert client.get(f"/projects/{project.id}/packages").json() == [
        {"folder": "", "kind": "python", "title": "Python", "listed": ["fastapi"]}, {"folder": "web", "kind": "node", "title": "Node", "listed": ["react", "vite"]},
    ]

    client.post(f"/projects/{project.id}/packages", json={"kind": "python", "packages": ["sqlalchemy", "fastapi", "pydantic-settings>=2"]})

    # It is written into what the project says it needs, once, and the name with a > in it is quoted for the command line
    assert (tmp_path / "shop" / "requirements.txt").read_text() == "fastapi\nsqlalchemy\npydantic-settings>=2\n"
    assert ran[-1][0].endswith('-m pip install "sqlalchemy" "fastapi" "pydantic-settings>=2"') and ran[-1][1] == ""

    client.post(f"/projects/{project.id}/packages", json={"folder": "web", "kind": "node", "packages": ["zustand"]})
    client.post(f"/projects/{project.id}/packages", json={"folder": "web", "kind": "node", "update": True})
    client.post(f"/projects/{project.id}/packages", json={"kind": "python", "update": True})

    assert [(run, inside) for run, inside, _ in ran[-3:-1]] == [("pnpm add zustand", "web"), ("pnpm update", "web")]
    assert ran[-1][0].endswith("-m pip install --upgrade -r requirements.txt")


def test_packages_for_a_project_are_refused_when_they_are_not_names_or_not_for_a_folder_that_takes_them(client, session, tmp_path):
    project = packaged(tmp_path, session)

    assert "cannot be the name of a Node package" in client.post(f"/projects/{project.id}/packages", json={"folder": "web", "kind": "node", "packages": ["left-pad && calc"]}).json()["detail"]
    assert "not a folder of this project that takes packages" in client.post(f"/projects/{project.id}/packages", json={"folder": "web", "kind": "python", "packages": ["x"]}).json()["detail"]
    assert "Name at least one package" in client.post(f"/projects/{project.id}/packages", json={"kind": "python"}).json()["detail"]
