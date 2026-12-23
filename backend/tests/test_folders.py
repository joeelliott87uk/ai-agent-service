import asyncio
import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Agent, RunRecord, User
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import folders
from app.runtime.agents import run_agent
from app.runtime.folders import Refused
from app.runtime.pricing import Budget
from app.runtime.swarm import DEFAULTS as TEAM_DEFAULTS
from app.runtime.team import Team
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from app.tools import file_tools
from app.tools.catalog import build_tools
from app.tools.workspace_tools import agent_workspace
from main import app


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The app's own storage, moved somewhere throwaway so a test never touches the real one."""
    place = tmp_path / "app" / "workspace"
    place.mkdir(parents=True)
    monkeypatch.setattr(file_tools, "WORKSPACE", place)
    monkeypatch.setattr(folders, "APP", place.parent)

    return place


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "projects" / "shop"
    (folder / "app").mkdir(parents=True)
    (folder / "app" / "cart.py").write_text("def total():\n    return 0\n", encoding="utf-8")
    (folder.parent / "secret.txt").write_text("not the agent's business", encoding="utf-8")

    return folder.resolve()


def save_agent(session, owner=None, **extra):
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.", owner_id=owner, **extra)
    session.add(agent)
    session.commit()

    return agent


def everything_in(folder):
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


# What may be trusted.

def test_a_project_folder_can_be_trusted(home, project):
    assert folders.check(str(project)) == project


@pytest.mark.parametrize("path, why", [
    ("", "Give the full path of the folder."),
    ("projects/shop", "Give the full path of the folder."),
])
def test_a_path_that_is_not_whole_is_refused(home, path, why):
    with pytest.raises(Refused, match=why):
        folders.check(path)


def test_a_folder_that_is_missing_or_is_a_file_is_refused(home, project):
    with pytest.raises(Refused, match="does not exist"):
        folders.check(str(project / "nowhere"))

    with pytest.raises(Refused, match="a file, not a folder"):
        folders.check(str(project / "app" / "cart.py"))


def test_a_drive_the_home_folder_and_anything_above_it_are_too_much(home, project):
    with pytest.raises(Refused, match="whole drive"):
        folders.check(Path.home().anchor)

    with pytest.raises(Refused, match="home folder is too much"):
        folders.check(str(Path.home()))

    if Path.home().parent != Path(Path.home().anchor):
        with pytest.raises(Refused, match="home folder is too much"):
            folders.check(str(Path.home().parent))


def test_the_running_app_cannot_be_trusted_from_inside_or_above(home, tmp_path):
    for place in (home.parent, home, tmp_path):
        with pytest.raises(Refused, match="holds this app while it is running"):
            folders.check(str(place))


def test_a_link_is_followed_so_the_real_folder_is_what_gets_checked(home, project, tmp_path):
    link = tmp_path / "shortcut"

    try:
        os.symlink(home.parent, link, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")

    with pytest.raises(Refused, match="holds this app"):  # a link to the app is the app
        folders.check(str(link))


# Trusting, using and forgetting.

def test_trusting_a_folder_puts_the_agent_to_work_in_it(home, project, session):
    agent = save_agent(session)

    assert folders.working_folder(session, agent.id) == agent_workspace(agent.id)

    folders.trust(session, agent, str(project))

    assert folders.working_folder(session, agent.id) == project
    assert folders.listing(session, agent) == {
        "folders": [{"id": str(folders.of(session, agent.id)[0].id), "path": str(project), "name": "shop", "in_use": True, "missing": False, "project_id": None}], "max_folders": 1,
    }


def test_one_folder_is_the_default_and_the_owner_can_allow_more(home, project, session, tmp_path):
    agent = save_agent(session)
    second = tmp_path / "projects" / "blog"
    second.mkdir()
    folders.trust(session, agent, str(project))

    with pytest.raises(Refused, match="already has 1 trusted folder, which is the most allowed"):
        folders.trust(session, agent, str(second))

    with pytest.raises(Refused, match="already trusted"):
        folders.trust(session, agent, str(project))

    folders.save(session, None, {"max_folders": 2})
    folders.trust(session, agent, str(second))

    assert [(Path(f.path).name, f.in_use) for f in folders.of(session, agent.id)] == [("shop", False), ("blog", True)]  # the newest is the one in use
    assert folders.working_folder(session, agent.id) == second.resolve()

    folders.use(session, agent, folders.of(session, agent.id)[0].id)

    assert folders.working_folder(session, agent.id) == project

    folders.use(session, agent, None)

    assert folders.working_folder(session, agent.id) == agent_workspace(agent.id)  # none in use: back to its own workspace


def test_forgetting_a_folder_ends_the_trust_and_leaves_every_file_alone(home, project, session):
    agent = save_agent(session)
    before = everything_in(project)
    added = folders.trust(session, agent, str(project))

    folders.forget(session, agent, added.id)

    assert folders.of(session, agent.id) == [] and folders.working_folder(session, agent.id) == agent_workspace(agent.id)
    assert project.is_dir() and everything_in(project) == before

    with pytest.raises(LookupError):
        folders.forget(session, agent, added.id)


def test_deleting_the_agent_ends_its_trust_and_leaves_the_folder(home, project, session):
    agent = save_agent(session)
    folders.trust(session, agent, str(project))

    session.delete(agent)
    session.commit()

    assert session.query(folders.TrustedFolder).count() == 0 and (project / "app" / "cart.py").is_file()


def test_a_trusted_folder_that_has_gone_sends_the_agent_back_to_its_own_workspace(home, session, tmp_path):
    agent = save_agent(session)
    gone = tmp_path / "projects" / "old"
    gone.mkdir(parents=True)
    folders.trust(session, agent, str(gone))
    gone.rmdir()

    assert folders.working_folder(session, agent.id) == agent_workspace(agent.id)
    assert folders.listing(session, agent)["folders"][0]["missing"] is True


# Containment.

def call(tools, name, **arguments):
    tool = next(tool for tool in tools if tool.name == name)

    return tool.function(**arguments)


def test_an_agent_in_a_trusted_folder_reaches_nothing_outside_it(home, project):
    tools = build_tools(FakeProvider([]), workspace=project, trusted=True)

    assert "def total" in call(tools, "read_file", path="app/cart.py", start_line=0, end_line=0)

    for outside in ("../secret.txt", "app/../../secret.txt", str(project.parent / "secret.txt")):
        with pytest.raises(PermissionError):
            call(tools, "read_file", path=outside, start_line=0, end_line=0)

        with pytest.raises(PermissionError):
            call(tools, "write_file", path=outside, content="mine now", overwrite=True)

    with pytest.raises(PermissionError):
        call(tools, "list_files", path="..", depth=1)

    assert (project.parent / "secret.txt").read_text(encoding="utf-8") == "not the agent's business"


def test_a_link_inside_the_folder_is_not_a_way_out(home, project):
    try:
        os.symlink(project.parent, project / "way_out", target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")

    tools = build_tools(FakeProvider([]), workspace=project, trusted=True)

    with pytest.raises(PermissionError):
        call(tools, "read_file", path="way_out/secret.txt", start_line=0, end_line=0)

    with pytest.raises(PermissionError):
        call(tools, "write_file", path="way_out/secret.txt", content="mine now", overwrite=True)


def test_the_folder_itself_cannot_be_written_over(home, project):
    tools = build_tools(FakeProvider([]), workspace=project, trusted=True)

    for itself in ("", ".", "app/.."):
        with pytest.raises((PermissionError, IsADirectoryError)):
            call(tools, "write_file", path=itself, content="gone", overwrite=True)

    assert project.is_dir() and (project / "app" / "cart.py").is_file()


# What the app keeps about the work stays out of the folder.

def test_snapshots_of_a_trusted_folder_are_kept_in_the_apps_own_storage(home, project, session):
    agent = save_agent(session)
    snapshots = folders.snapshots_for(agent.id, project, uuid.uuid4())

    if not snapshots.available():
        pytest.skip("git is not installed")

    before, beside = everything_in(project), sorted(p.name for p in project.parent.iterdir())
    snapshots.take("start")
    (project / "app" / "cart.py").write_text("def total():\n    return 42\n", encoding="utf-8")
    snapshots.take("after the fix")

    assert snapshots.git_dir.is_relative_to(home / "agents" / ".snapshots") and (snapshots.git_dir / "HEAD").is_file()
    assert everything_in(project) == before and sorted(p.name for p in project.parent.iterdir()) == beside  # nothing added in it or beside it
    assert "checkpoint 2" in snapshots.listing()


def test_an_agents_own_workspace_keeps_its_snapshots_where_they_always_were(home, session):
    agent = save_agent(session)
    own = agent_workspace(agent.id)

    assert folders.snapshot_store(agent.id, own) is None and folders.copies(agent.id, own) is None
    assert folders.snapshots_for(agent.id, own, uuid.uuid4()).git_dir == own.parent / ".snapshots" / own.name


def test_two_folders_with_the_same_name_do_not_share_a_store(home, session, tmp_path):
    agent = save_agent(session)

    assert folders.snapshot_store(agent.id, tmp_path / "a" / "shop") != folders.snapshot_store(agent.id, tmp_path / "b" / "shop")


def test_builders_copies_of_a_trusted_folder_are_made_in_the_apps_own_storage(home, project, session):
    agent = save_agent(session)
    seen = []
    replies = [
        ModelReply(tool_calls=[ToolCall(id="1", name="write_file", arguments={"path": "app/cart.py", "content": "def total():\n    return 42\n", "overwrite": True})]),
        ModelReply(message="Done."), ModelReply(message="VERDICT: PASS"),
    ]
    provider = FakeProvider(replies)

    async def get_provider(model_id):
        return provider

    async def watched(message, **options):
        seen.append(Path(options["workspace"]))

        return await run_agent(message, **options)

    team = Team(
        {**TEAM_DEFAULTS, "confirm": False}, watched, "Atlas", "gpt-6.2-sol", ["read_file", "write_file"], project, True, Budget("gpt-6.2-sol"),
        get_provider=get_provider, copies=folders.copies(agent.id, project),
    )
    beside = sorted(p.name for p in project.parent.iterdir())
    answer = asyncio.run(team.assign("cart", "Fix total().", ["app/cart.py"], "", ""))

    assert "merged (app/cart.py)" in answer and (project / "app" / "cart.py").read_text(encoding="utf-8") == "def total():\n    return 42\n"
    assert all(copy.is_relative_to(home / "agents" / ".team") for copy in seen)
    assert sorted(p.name for p in project.parent.iterdir()) == beside and everything_in(project) == ["app", "app/cart.py"]


# Through the API.

@pytest.fixture
def provider(session, monkeypatch):
    fake = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def test_a_folder_is_only_added_with_a_yes_to_trusting_it(home, project, provider, session):
    agent = save_agent(session)
    client = TestClient(app)
    path = f"/agents/{agent.id}/folders"

    assert client.get(path).json() == {"folders": [], "max_folders": 1}
    assert client.post(path, json={"path": str(project), "trusted": False}).status_code == 422
    assert client.post(path, json={"path": str(project)}).status_code == 422
    assert client.get(path).json()["folders"] == []

    added = client.post(path, json={"path": str(project), "trusted": True})

    assert added.status_code == 201 and [(f["name"], f["in_use"]) for f in added.json()["folders"]] == [("shop", True)]

    refused = client.post(path, json={"path": str(home.parent), "trusted": True})

    assert refused.status_code == 422 and "holds this app" in refused.json()["detail"]


def test_removing_a_folder_through_the_api_never_deletes_it(home, project, provider, session):
    agent = save_agent(session)
    client = TestClient(app)
    path = f"/agents/{agent.id}/folders"
    folder = client.post(path, json={"path": str(project), "trusted": True}).json()["folders"][0]

    assert client.put(f"{path}/use", json={"folder_id": None}).json()["folders"][0]["in_use"] is False
    assert client.put(f"{path}/use", json={"folder_id": folder["id"]}).json()["folders"][0]["in_use"] is True
    assert client.put(f"{path}/use", json={"folder_id": str(uuid.uuid4())}).status_code == 404

    assert client.delete(f"{path}/{folder['id']}").json()["folders"] == []
    assert client.delete(f"{path}/{folder['id']}").status_code == 404
    assert everything_in(project) == ["app", "app/cart.py"]


def test_browsing_shows_folder_names_and_nothing_else(home, project, provider):
    (project / ".git").mkdir()
    (project / "docs").mkdir()
    shown = TestClient(app).get("/folders/browse", params={"path": str(project)}).json()

    assert shown["path"] == str(project) and shown["name"] == "shop" and shown["parent"] == str(project.parent)
    assert [folder["name"] for folder in shown["folders"]] == ["app", "docs"]  # no files, and no hidden folders
    assert shown["roots"][0]["path"] == str(Path.home())
    assert TestClient(app).get("/folders/browse", params={"path": str(project / "nowhere")}).status_code == 422
    assert TestClient(app).get("/folders/browse").json()["path"] == str(Path.home().resolve())


def test_the_number_of_folders_is_a_setting(home, provider, session):
    client = TestClient(app)

    assert client.get("/settings/folders").json() == {"max_folders": 1}
    assert client.put("/settings/folders", json={"max_folders": 3}).json() == {"max_folders": 3} and folders.load(session, None) == {"max_folders": 3}

    for bad in ({"max_folders": 0}, {"max_folders": 21}, {"surprise": 1}):
        assert client.put("/settings/folders", json=bad).status_code == 422


def test_with_sign_in_on_a_folder_can_only_be_trusted_for_your_own_agent(home, project, provider, session, monkeypatch):
    from app.auth.sessions import COOKIE, start_session

    monkeypatch.setenv("AUTH", "on")
    joe, sam = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([joe, sam])
    session.commit()
    agent = save_agent(session, owner=joe.id)

    def client(user=None):
        made = TestClient(app)

        if user is not None:
            made.cookies.set(COOKIE, start_session(session, user))

        return made

    path = f"/agents/{agent.id}/folders"

    assert client().get(path).status_code == 401 and client().get("/folders/browse").status_code == 401
    assert client(sam).post(path, json={"path": str(project), "trusted": True}).status_code == 404
    assert client(joe).post(path, json={"path": str(project), "trusted": True}).status_code == 201
    assert client(sam).get(path).status_code == 404


def test_a_chat_works_in_the_trusted_folder_and_the_run_remembers_where(home, project, provider, session):
    agent = save_agent(session, autonomous=True, tools=["read_file", "write_file"])
    folders.trust(session, agent, str(project))
    provider.replies = [
        ModelReply(tool_calls=[ToolCall(id="1", name="write_file", arguments={"path": "app/tax.py", "content": "RATE = 0.2\n", "overwrite": False})]),
        ModelReply(message="Added the tax rate."),
    ]

    reply = TestClient(app).post("/chat", json={"message": "Add a tax rate.", "agent_id": str(agent.id)})

    assert reply.status_code == 200 and reply.json()["response"] == "Added the tax rate."
    assert (project / "app" / "tax.py").read_text(encoding="utf-8") == "RATE = 0.2\n" and not (agent_workspace(agent.id) / "app").exists()
    assert session.query(RunRecord).one().folder == str(project)
    assert "the user's own project folder, shop" in provider.systems[0] and "such as the images of a website you are building, go in it" in provider.systems[0]
    assert sorted(p.name for p in project.parent.iterdir()) == ["secret.txt", "shop"]  # nothing left beside the folder
    # The files are already on the user's computer, so the agent is told to point at them, not to package them
    assert "Do not zip it and do not use share_file" in provider.systems[0] and "they cannot see your workspace" not in provider.systems[0]
    assert "share_file" not in provider.tool_names[0]

    listed = TestClient(app).get(f"/agents/{agent.id}/files", params={"path": "app"}).json()

    assert [entry["name"] for entry in listed["entries"]] == ["cart.py", "tax.py"]  # the Files panel shows the folder


def test_a_chat_without_a_trusted_folder_works_in_the_agents_own_workspace(home, provider, session):
    agent = save_agent(session, autonomous=True, tools=["read_file", "write_file"])
    provider.replies = [
        ModelReply(tool_calls=[ToolCall(id="1", name="write_file", arguments={"path": "note.txt", "content": "hi", "overwrite": False})]),
        ModelReply(message="Done."),
    ]

    TestClient(app).post("/chat", json={"message": "Write a note.", "agent_id": str(agent.id)})

    assert (agent_workspace(agent.id) / "note.txt").is_file() and session.query(RunRecord).one().folder is None
    assert "project folder" not in provider.systems[0]
    assert "call share_file so they get a download link" in provider.systems[0] and "share_file" in provider.tool_names[0]


def test_a_paused_run_only_carries_on_in_a_folder_that_is_still_trusted(home, project, provider, session):
    agent = save_agent(session, autonomous=True, tools=["read_file", "write_file"])
    added = folders.trust(session, agent, str(project))
    record = RunRecord(agent_id=agent.id, goal="Fix it", status="paused", folder=str(project))
    session.add(record)
    session.commit()

    assert folders.run_folder(session, record) == project

    folders.use(session, agent, None)

    assert folders.run_folder(session, record) == project  # another folder being in use does not move a run that is under way

    folders.forget(session, agent, added.id)

    with pytest.raises(Refused, match="no longer trusted"):
        folders.run_folder(session, record)

    refused = TestClient(app).post("/chat", json={"message": "carry on", "agent_id": str(agent.id), "resume_run": str(record.id)})

    assert refused.status_code == 409 and "no longer trusted" in refused.json()["detail"]
    assert session.get(RunRecord, record.id).status == "paused"  # and it is still there to resume once the folder is trusted again
