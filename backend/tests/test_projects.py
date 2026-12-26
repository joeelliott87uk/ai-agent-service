import asyncio
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import forks
from app.persistence.database import get_session
from app.persistence.models import Agent, Project, User
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import copies, folders, locks, projects
from app.runtime.agents import run_agent
from app.runtime.folders import Refused
from app.runtime.locks import Locked
from app.runtime.pricing import Budget
from app.runtime.snapshots import Snapshots
from app.runtime.swarm import DEFAULTS as TEAM_DEFAULTS
from app.runtime.team import Team
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from app.tools import file_tools
from app.tools.catalog import build_tools
from app.tools.sandbox_tools import DEFAULT_IMAGE, sandbox_args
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


@pytest.fixture(autouse=True)
def no_locks_left_over():
    locks.HELD.clear()

    yield

    locks.HELD.clear()


@pytest.fixture
def folder(tmp_path):
    """A project with something worth protecting in it: weights, a dataset, and ordinary code beside them."""
    place = tmp_path / "work" / "lab"
    (place / "models" / "v1").mkdir(parents=True)
    (place / "data" / "frozen").mkdir(parents=True)
    (place / "src").mkdir()
    (place / "models" / "v1" / "weights.bin").write_bytes(b"\x00weights\x01")
    (place / "models" / "notes.md").write_text("which run made v1\n", encoding="utf-8")
    (place / "data" / "frozen" / "set.jsonl").write_text('{"a": 1}\n', encoding="utf-8")
    (place / "data" / "scratch.txt").write_text("free to change\n", encoding="utf-8")
    (place / "src" / "train.py").write_text("STEPS = 10\n", encoding="utf-8")

    return place.resolve()


def save_agent(session, owner=None, name="Atlas", **extra):
    agent = Agent(name=name, description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.", owner_id=owner, **extra)
    session.add(agent)
    session.commit()

    return agent


def call(tools, name, **arguments):
    return next(tool for tool in tools if tool.name == name).function(**arguments)


def everything(place):
    """Every file under a folder with what is in it, to show that nothing changed."""
    return {path.relative_to(place).as_posix(): path.read_bytes() for path in sorted(place.rglob("*")) if path.is_file()}


# A project belongs to the owner, and agents are let into it.

def test_a_folder_is_opened_as_a_project_before_any_agent_is_involved(home, folder, session):
    project = projects.open_folder(session, None, str(folder))

    assert (project.name, project.path, project.locked) == ("lab", str(folder), [])
    assert projects.listing(session, None) == [{
        "id": str(project.id), "name": "lab", "path": str(folder), "missing": False, "locked": [], "agents": [], "opened_at": project.opened_at.isoformat(),
    }]


def test_opening_the_same_folder_again_is_the_same_project(home, folder, session):
    first = projects.open_folder(session, None, str(folder))
    again = projects.open_folder(session, None, str(folder / "src" / ".."), name="The lab")

    assert again.id == first.id and again.name == "The lab" and session.query(Project).count() == 1


def test_the_folders_that_cannot_be_trusted_cannot_be_opened_either(home, folder, session):
    for path, why in ((str(home.parent), "holds this app"), (str(Path.home()), "home folder is too much"), (str(folder / "nowhere"), "does not exist"), ("lab", "full path")):
        with pytest.raises(Refused, match=why):
            projects.open_folder(session, None, path)

    assert session.query(Project).count() == 0


def test_the_project_opened_last_comes_first(home, folder, session, tmp_path):
    other = tmp_path / "work" / "site"
    other.mkdir()
    projects.open_folder(session, None, str(folder))
    projects.open_folder(session, None, str(other))

    assert [p["name"] for p in projects.listing(session, None)] == ["site", "lab"]

    projects.open_folder(session, None, str(folder))

    assert [p["name"] for p in projects.listing(session, None)] == ["lab", "site"]


def test_any_number_of_agents_can_be_let_into_one_project(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    atlas, vega = save_agent(session), save_agent(session, name="Vega")

    projects.let_in(session, project, atlas)
    projects.let_in(session, project, vega)

    assert folders.working_folder(session, atlas.id) == folder and folders.working_folder(session, vega.id) == folder
    assert projects.shown(session, project)["agents"] == [{"id": str(atlas.id), "in_use": True}, {"id": str(vega.id), "in_use": True}]

    projects.let_in(session, project, atlas)  # twice is once

    assert len(folders.of(session, atlas.id)) == 1


def test_being_let_into_a_project_does_not_use_up_an_agents_own_folders(home, folder, session, tmp_path):
    own = tmp_path / "work" / "own"
    own.mkdir()
    agent = save_agent(session)
    folders.trust(session, agent, str(own))  # the one folder an agent may be trusted with by default
    project = projects.open_folder(session, None, str(folder))

    projects.let_in(session, project, agent)

    assert folders.working_folder(session, agent.id) == folder
    assert [(Path(row.path).name, row.in_use) for row in folders.of(session, agent.id)] == [("own", False), ("lab", True)]

    with pytest.raises(Refused, match="already has 1 trusted folder"):  # the limit on its own folders still holds
        folders.trust(session, agent, str(tmp_path / "work"))


def test_a_folder_already_trusted_for_an_agent_becomes_its_way_into_the_project(home, folder, session):
    agent = save_agent(session)
    row = folders.trust(session, agent, str(folder))
    project = projects.open_folder(session, None, str(folder))

    projects.let_in(session, project, agent)

    assert [r.id for r in folders.of(session, agent.id)] == [row.id] and folders.of(session, agent.id)[0].project_id == project.id


def test_taking_an_agent_out_sends_it_back_to_its_own_workspace(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    agent = save_agent(session)
    projects.let_in(session, project, agent)
    before = everything(folder)

    projects.take_out(session, project, agent)

    assert folders.working_folder(session, agent.id) == agent_workspace(agent.id) and everything(folder) == before

    with pytest.raises(LookupError):
        projects.take_out(session, project, agent)


def test_closing_a_project_ends_every_way_in_and_leaves_the_folder_exactly_as_it_was(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    agent = save_agent(session)
    projects.let_in(session, project, agent)
    projects.lock(session, project, ["models"])
    before = everything(folder)

    projects.close(session, project)

    assert session.query(Project).count() == 0 and folders.of(session, agent.id) == [] and locks.of(folder) == ()
    assert everything(folder) == before


def test_an_agent_of_somebody_else_is_never_let_in(home, folder, session):
    joe, sam = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([joe, sam])
    session.commit()
    project = projects.open_folder(session, joe.id, str(folder))

    with pytest.raises(LookupError):
        projects.let_in(session, project, save_agent(session, owner=sam.id))

    with pytest.raises(LookupError):
        projects.find(session, project.id, sam.id)

    assert projects.find(session, project.id, joe.id).id == project.id and projects.listing(session, sam.id) == []


# Locking.

def test_the_owner_locks_files_and_folders_and_a_lock_inside_another_is_dropped(home, folder, session):
    project = projects.open_folder(session, None, str(folder))

    kept = projects.lock(session, project, ["models/v1/weights.bin", "data\\frozen", "models", "./data/frozen/"])

    assert kept == ["data/frozen", "models"] and locks.of(folder) == ("data/frozen", "models")
    assert projects.shown(session, project)["locked"] == [{"path": "data/frozen", "missing": False}, {"path": "models", "missing": False}]

    assert projects.lock(session, project, []) == [] and locks.of(folder) == ()


@pytest.mark.parametrize("path, why", [
    ("", "inside the project"), ("..", "inside the project"), ("../lab2", "inside the project"), ("src/../..", "inside the project"),
    ("C:/Windows", "inside the project"), ("models/v2", "is not in the project"),
])
def test_a_lock_must_name_something_that_is_in_the_project(home, folder, session, path, why):
    project = projects.open_folder(session, None, str(folder))

    with pytest.raises(Refused, match=why):
        projects.lock(session, project, ["src", path])

    assert project.locked == [] and locks.of(folder) == ()


def test_a_lock_on_something_that_has_since_gone_is_kept_and_shown_as_missing(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    projects.lock(session, project, ["data/scratch.txt"])
    (folder / "data" / "scratch.txt").unlink()  # the owner's own doing: nothing else could have

    assert projects.lock(session, project, ["data/scratch.txt", "src"]) == ["data/scratch.txt", "src"]
    assert projects.shown(session, project)["locked"][0] == {"path": "data/scratch.txt", "missing": True}


def test_the_locks_are_back_after_a_restart(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    projects.lock(session, project, ["models"])
    locks.HELD.clear()  # the memory of a process that has ended

    locks.load(session)

    assert locks.of(folder) == ("models",)


def test_a_projects_folders_can_be_looked_through_to_pick_what_to_lock(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    projects.lock(session, project, ["models"])

    top = projects.entries(project)

    assert top["path"] == "" and top["more"] is False
    assert [(e["name"], e["kind"], e["locked_by"]) for e in top["entries"]] == [("data", "folder", None), ("models", "folder", "models"), ("src", "folder", None)]

    inside = projects.entries(project, "models")

    assert inside["path"] == "models"
    assert [(e["path"], e["kind"], e["size"], e["locked_by"]) for e in inside["entries"]] == [("models/v1", "folder", None, "models"), ("models/notes.md", "file", 18, "models")]


def test_looking_through_a_project_never_leaves_it(home, folder, session, tmp_path):
    project = projects.open_folder(session, None, str(folder))
    (folder.parent / "private.txt").write_text("not part of the project", encoding="utf-8")

    for path in ("..", "src/../..", str(folder.parent), "src/train.py", "nowhere"):
        with pytest.raises(Refused):
            projects.entries(project, path)

    try:
        os.symlink(folder.parent, folder / "way-out", target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")

    assert "way-out" not in [e["name"] for e in projects.entries(project)["entries"]]

    with pytest.raises(Refused):
        projects.entries(project, "way-out")


# The owner's editor.

def test_a_file_is_opened_exactly_as_it_is_on_disk(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    (folder / "src" / "windows.py").write_bytes(b"A = 1\r\nB = 2\r\n")
    (folder / "src" / "marked.py").write_bytes(b"\xef\xbb\xbfNAME = 'caf\xc3\xa9'\n")

    opened = projects.read_file(project, "src/windows.py")

    assert (opened["path"], opened["name"], opened["content"], opened["bom"], opened["locked_by"]) == ("src/windows.py", "windows.py", "A = 1\r\nB = 2\r\n", False, None)
    assert projects.read_file(project, "src/marked.py")["content"] == "NAME = 'café'\n" and projects.read_file(project, "src/marked.py")["bom"] is True


def test_what_is_not_text_is_too_large_or_is_not_a_file_is_not_opened(home, folder, session, monkeypatch):
    project = projects.open_folder(session, None, str(folder))
    (folder / "data" / "latin.txt").write_bytes(b"caf\xe9")

    for path, why in (("models/v1/weights.bin", "not a text file"), ("data/latin.txt", "not a text file"), ("src", "is not a file"), ("nowhere.py", "is not a file"), ("../outside.txt", "not inside"), ("", "Give the path")):
        with pytest.raises(Refused, match=why):
            projects.read_file(project, path)

    monkeypatch.setattr(projects, "MOST_EDITED_BYTES", 5)

    with pytest.raises(Refused, match="too large to open"):
        projects.read_file(project, "src/train.py")


def test_saving_writes_what_was_sent_byte_for_byte(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    (folder / "src" / "marked.py").write_bytes(b"\xef\xbb\xbfA = 1\r\n")
    opened = projects.read_file(project, "src/marked.py")

    saved = projects.write_file(project, "src/marked.py", "A = 2\r\nB = 'é'\r\n", opened["version"], opened["bom"])

    assert (folder / "src" / "marked.py").read_bytes() == b"\xef\xbb\xbfA = 2\r\nB = '\xc3\xa9'\r\n"
    assert saved["version"] != opened["version"] and saved["version"] == projects.read_file(project, "src/marked.py")["version"]


def test_a_file_changed_on_disk_since_it_was_opened_is_not_saved_over(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    opened = projects.read_file(project, "src/train.py")
    (folder / "src" / "train.py").write_text("STEPS = 5000  # an agent got here first\n", encoding="utf-8")

    with pytest.raises(projects.Changed, match="train.py was changed on disk after you opened it"):
        projects.write_file(project, "src/train.py", "STEPS = 11\n", opened["version"])

    assert "an agent got here first" in (folder / "src" / "train.py").read_text(encoding="utf-8")

    projects.write_file(project, "src/train.py", "STEPS = 11\n", None)  # the owner says: mine, over whatever is there

    assert (folder / "src" / "train.py").read_text(encoding="utf-8") == "STEPS = 11\n"


def test_the_owner_can_edit_what_is_locked_because_a_lock_is_for_agents(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    projects.lock(session, project, ["models"])
    opened = projects.read_file(project, "models/notes.md")

    assert opened["locked_by"] == "models"

    saved = projects.write_file(project, "models/notes.md", "my own note\n", opened["version"])

    assert saved["locked_by"] == "models" and (folder / "models" / "notes.md").read_text(encoding="utf-8") == "my own note\n"


def test_a_new_file_is_made_with_its_folders_and_never_over_one_that_is_there(home, folder, session):
    project = projects.open_folder(session, None, str(folder))

    made = projects.write_file(project, "docs/guide/start.md", "# Start\n", create=True)

    assert made["path"] == "docs/guide/start.md" and (folder / "docs" / "guide" / "start.md").read_text(encoding="utf-8") == "# Start\n"

    for path, why in (("src/train.py", "already in the project"), ("../escape.py", "not inside"), ("src/ /x.py", "plain path")):
        with pytest.raises(Refused, match=why):
            projects.write_file(project, path, "x", create=True)

    assert (folder / "src" / "train.py").read_text(encoding="utf-8") == "STEPS = 10\n" and not (folder.parent / "escape.py").exists()


def test_saving_a_file_that_has_gone_or_is_outside_is_refused(home, folder, session):
    project = projects.open_folder(session, None, str(folder))

    for path, why in (("src/gone.py", "no longer a file"), ("../outside.txt", "not inside"), ("src", "no longer a file")):
        with pytest.raises(Refused, match=why):
            projects.write_file(project, path, "x", None)


def test_a_file_is_found_by_typing_part_of_its_name_best_match_first(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    (folder / "src" / "trainer").mkdir()
    (folder / "src" / "trainer" / "loop.py").write_text("", encoding="utf-8")
    (folder / "node_modules" / "train").mkdir(parents=True)
    (folder / "node_modules" / "train" / "index.js").write_text("", encoding="utf-8")

    assert projects.find_files(project, "train")["files"] == ["src/train.py", "src/trainer/loop.py"]  # in the name first, then in a folder. Never node_modules
    assert projects.find_files(project, "SRC Loop")["files"] == ["src/trainer/loop.py"]  # letters in order, gaps and capitals allowed
    assert projects.find_files(project, "zzz") == {"files": [], "more": False}
    assert projects.find_files(project, "")["files"][:2] == ["src/train.py", "models/notes.md"]  # nothing typed: the files nearest the top, shortest path first


def test_a_search_gives_back_only_the_best_and_says_there_are_more(home, folder, session, monkeypatch):
    project = projects.open_folder(session, None, str(folder))
    monkeypatch.setattr(projects, "MOST_FOUND", 2)

    assert projects.find_files(project, "")["more"] is True and len(projects.find_files(project, "")["files"]) == 2


# The owner's own files: new folders, renaming, moving and deleting.

def test_a_folder_is_made_and_never_over_something_that_is_there(home, folder, session):
    project = projects.open_folder(session, None, str(folder))

    assert projects.make_folder(project, "docs/guides") == {"path": "docs/guides", "name": "guides"} and (folder / "docs" / "guides").is_dir()

    for path, why in (("src", "already in the project"), ("docs/guides", "already in the project"), ("../beside", "not inside"), ("a/ /b", "plain path")):
        with pytest.raises(Refused, match=why):
            projects.make_folder(project, path)

    assert not (folder.parent / "beside").exists()


def test_a_file_or_folder_is_renamed_or_moved_inside_the_project(home, folder, session):
    project = projects.open_folder(session, None, str(folder))

    assert projects.move(session, project, "src/train.py", "src/fit.py") == {"from": "src/train.py", "to": "src/fit.py", "kind": "file"}
    assert projects.move(session, project, "src", "code/python")["kind"] == "folder"  # the folders on the way are made
    assert (folder / "code" / "python" / "fit.py").read_text(encoding="utf-8") == "STEPS = 10\n" and not (folder / "src").exists()


def test_nothing_is_ever_moved_onto_something_else_out_of_the_project_or_into_itself(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    before = everything(folder)

    for source, target, why in (
        ("src/train.py", "data/scratch.txt", "already in the project"), ("src", "models", "already in the project"),
        ("src/train.py", "../train.py", "not inside"), ("../lab", "src/lab", "not inside"),
        ("src", "src/inner/src", "into itself"), ("nowhere.py", "src/x.py", "is not in the project"), ("src/train.py", "src/ /x.py", "plain path"),
    ):
        with pytest.raises(Refused, match=why):
            projects.move(session, project, source, target)

    assert everything(folder) == before and not (folder.parent / "train.py").exists()


def test_a_lock_moves_with_what_it_is_on(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    projects.lock(session, project, ["models/v1", "data/frozen"])

    projects.move(session, project, "models", "weights")

    assert project.locked == ["data/frozen", "weights/v1"] and locks.of(folder) == ("data/frozen", "weights/v1")

    projects.move(session, project, "data/frozen", "data/final")

    assert project.locked == ["data/final", "weights/v1"]

    with pytest.raises(Locked):  # and an agent still cannot touch it where it landed
        file_tools.write_file_from(folder, "weights/v1/weights.bin", "x", True)


def test_what_the_owner_deletes_can_be_put_back_exactly_as_it_was(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    before = everything(folder)

    gone = projects.delete(project, "models")
    also = projects.delete(project, "src/train.py")

    assert gone["path"] == "models" and not (folder / "models").exists() and not (folder / "src" / "train.py").exists()
    assert not [path for path in folder.rglob("*") if ".deleted" in path.parts]  # nothing of ours is left in the project

    assert projects.restore(project, gone["id"]) == {"path": "models", "kind": "folder"}
    assert projects.restore(project, also["id"]) == {"path": "src/train.py", "kind": "file"}
    assert everything(folder) == before

    with pytest.raises(Refused, match="can no longer be put back"):  # once is enough
        projects.restore(project, gone["id"])


def test_putting_back_never_goes_over_something_that_has_been_put_there_since(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    gone = projects.delete(project, "src/train.py")
    (folder / "src" / "train.py").write_text("a new one\n", encoding="utf-8")

    with pytest.raises(Refused, match="is in the project again"):
        projects.restore(project, gone["id"])

    assert (folder / "src" / "train.py").read_text(encoding="utf-8") == "a new one\n"

    (folder / "src" / "train.py").unlink()

    assert projects.restore(project, gone["id"])["path"] == "src/train.py"  # still there to put back once the way is clear


def test_deleting_is_only_ever_of_something_in_the_project(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    (folder.parent / "private.txt").write_text("not part of the project", encoding="utf-8")

    for path, why in (("../private.txt", "not inside"), ("nowhere", "is not in the project"), ("", "Give the path"), (".", "not inside")):
        with pytest.raises(Refused, match=why):
            projects.delete(project, path)

    for kept in ("../../x", "zz", "g" * 32, ""):
        with pytest.raises(Refused):
            projects.restore(project, kept)

    assert (folder.parent / "private.txt").exists()


def test_deleting_a_link_removes_the_link_and_not_what_it_points_at(home, folder, session):
    project = projects.open_folder(session, None, str(folder))

    try:
        os.symlink(folder / "models", folder / "shortcut", target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")

    projects.delete(project, "shortcut")

    assert not (folder / "shortcut").is_symlink() and (folder / "models" / "v1" / "weights.bin").exists()


def test_what_was_deleted_more_than_a_week_ago_is_removed_for_good(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    old = projects.delete(project, "data/scratch.txt")
    stale = projects.bin_of(project) / old["id"]
    week_and_a_bit = stale.stat().st_mtime - 8 * 86400
    os.utime(stale, (week_and_a_bit, week_and_a_bit))

    recent = projects.delete(project, "src/train.py")  # deleting something tidies up first

    assert not stale.exists() and (projects.bin_of(project) / recent["id"]).is_dir()


# How the owner likes the editor.

def test_the_editor_settings_start_at_the_defaults_and_keep_what_is_set(session):
    from app.runtime import code_settings

    assert code_settings.load(session, None) == {"theme": "vs", "font_size": 13, "tab_size": 4, "word_wrap": False, "minimap": True, "autosave": False, "assist_model": "", "suggest": False, "format_on_save": False, "type_checking": "off"}

    saved = code_settings.save(session, None, {**code_settings.DEFAULTS, "theme": "vs-dark", "font_size": 15, "nonsense": 1})

    assert saved["theme"] == "vs-dark" and saved["font_size"] == 15 and "nonsense" not in saved
    assert code_settings.load(session, None) == saved


# What a lock stops.

def test_the_file_tools_read_what_is_locked_and_never_write_it(home, folder, session):
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["models", "data/frozen"])
    tools = build_tools(FakeProvider([]), workspace=folder, trusted=True)
    before = everything(folder)

    assert "which run made v1" in call(tools, "read_file", path="models/notes.md", start_line=0, end_line=0)
    assert "models/notes.md" in call(tools, "search_files", pattern="which run", path="")

    for path in ("models/notes.md", "models/v1/weights.bin", "models/v2/new.bin", "data/frozen/set.jsonl", "data/frozen/more.jsonl", "src/../models/notes.md"):
        with pytest.raises(Locked, match="locked by the owner"):
            call(tools, "write_file", path=path, content="mine now", overwrite=True)

    with pytest.raises(Locked, match="models/notes.md is locked by the owner \\(it is inside models, which is locked\\)"):
        call(tools, "edit_file", path="models/notes.md", edits=[{"find": "which", "replace": "no"}])

    assert everything(folder) == before

    call(tools, "write_file", path="data/scratch.txt", content="changed\n", overwrite=True)  # beside a lock, not in it
    call(tools, "edit_file", path="src/train.py", edits=[{"find": "10", "replace": "20"}])

    assert (folder / "data" / "scratch.txt").read_text(encoding="utf-8") == "changed\n" and (folder / "src" / "train.py").read_text(encoding="utf-8") == "STEPS = 20\n"


def test_a_link_to_a_locked_file_is_locked_too(home, folder, session):
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["models"])

    try:
        os.symlink(folder / "models" / "notes.md", folder / "src" / "shortcut.md")
    except OSError:
        pytest.skip("this account may not make links")

    tools = build_tools(FakeProvider([]), workspace=folder, trusted=True)

    with pytest.raises(Locked):
        call(tools, "write_file", path="src/shortcut.md", content="through the back door", overwrite=True)

    assert (folder / "models" / "notes.md").read_text(encoding="utf-8") == "which run made v1\n"


def test_a_download_never_lands_on_a_lock_or_on_a_folder_that_holds_one(home, folder, session):
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["models/v1"])
    tools = build_tools(FakeProvider([]), workspace=folder, trusted=True)

    for place in ("models/v1", "models/v1/sub", "models"):
        with pytest.raises(Locked):
            asyncio.run(call(tools, "download_repo", repo="someone/thing", ref="", folder=place))


def test_a_command_sees_each_lock_read_only_and_every_folder_above_it_pinned(home, folder, session):
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["models/v1/weights.bin", "data/frozen"])
    args = sandbox_args("rm -rf models", False, folder, "box", DEFAULT_IMAGE)
    mounts = [args[i + 1] for i, part in enumerate(args) if part == "--mount"]

    assert mounts == [
        f"type=bind,source={folder},target=/workspace",
        f"type=bind,source={folder / 'data'},target=/workspace/data",
        f"type=bind,source={folder / 'models'},target=/workspace/models",
        f"type=bind,source={folder / 'models' / 'v1'},target=/workspace/models/v1",
        f"type=bind,source={folder / 'data' / 'frozen'},target=/workspace/data/frozen,readonly",
        f"type=bind,source={folder / 'models' / 'v1' / 'weights.bin'},target=/workspace/models/v1/weights.bin,readonly",
    ]
    assert args.index("-w") > max(i for i, part in enumerate(args) if part == "--mount")  # before the image and the command, where Docker reads them


def test_a_project_with_no_locks_is_mounted_exactly_as_before(home, folder):
    args = sandbox_args("ls", False, folder, "box", DEFAULT_IMAGE)

    assert [args[i + 1] for i, part in enumerate(args) if part == "--mount"] == [f"type=bind,source={folder},target=/workspace"]


def test_a_path_with_a_comma_in_it_still_reaches_docker_whole(home, folder, session):
    (folder / "data" / "set, final").mkdir()
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["data/set, final"])

    assert locks.mounts(folder)[-1] == f'type=bind,"source={folder / "data" / "set, final"}","target=/workspace/data/set, final",readonly'


MOUNT_TEST = r"""
set -e
mount --bind "$1" "$1"
shift
while [ "$1" != "--" ]; do mount --bind "$1" "$1"; [ "$2" = ro ] && mount -o remount,bind,ro "$1"; shift 2; done
shift
cd "$1"
set +e
(echo changed > models/v1/weights.bin) 2>/dev/null && echo WROTE
rm -f models/v1/weights.bin 2>/dev/null; rm -rf models 2>/dev/null; rm -rf data 2>/dev/null
mv models elsewhere 2>/dev/null && echo MOVED-PARENT
mv models/v1 models/v2 2>/dev/null && echo MOVED-FOLDER
mv data/frozen data/thawed 2>/dev/null && echo MOVED-LOCK
(echo more >> data/frozen/set.jsonl) 2>/dev/null && echo APPENDED
echo free > src/new.py
echo done
"""


def test_the_kernel_refuses_every_way_a_command_could_change_or_move_what_is_locked(home, folder, session):
    """The same mounts Docker is given, made here for real in a private mount namespace, with a command doing its worst."""
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["models/v1/weights.bin", "data/frozen"])
    args = locks.mounts(folder, target=str(folder))
    made = [(part.split("source=")[1].split(",target=")[0], "ro" if part.endswith(",readonly") else "rw") for part in args if part != "--mount"]

    if shutil.which("unshare") is None or subprocess.run(["unshare", "-m", "true"], capture_output=True).returncode != 0:
        pytest.skip("this machine may not make a private mount namespace")

    locked_before = {path: data for path, data in everything(folder).items() if path.startswith(("models/v1/", "data/frozen/"))}
    flat = [word for pair in made for word in pair]
    done = subprocess.run(["unshare", "-m", "sh", "-c", MOUNT_TEST, "sh", str(folder), *flat, "--", str(folder)], capture_output=True, text=True, timeout=60)

    assert done.stdout.split() == ["done"], done.stdout + done.stderr  # none of WROTE, MOVED-PARENT, MOVED-FOLDER, MOVED-LOCK or APPENDED
    assert {path: data for path, data in everything(folder).items() if path in locked_before} == locked_before
    assert (folder / "src" / "new.py").read_text(encoding="utf-8") == "free\n"  # and ordinary work still goes through
    assert not (folder / "data" / "scratch.txt").exists() and not (folder / "models" / "notes.md").exists()  # what was beside a lock was the command's to remove


# Copies, checkpoints and other agents' files.

def test_a_copy_of_the_project_carries_its_locks_and_work_from_it_never_touches_them(home, folder, session):
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["models"])
    copy = home / "copy"
    before = copies.make(folder, copy)

    assert locks.of(copy) == ("models",)

    with pytest.raises(Locked):
        file_tools.write_file_from(copy, "models/notes.md", "changed in the copy", True)

    (copy / "models" / "notes.md").write_text("forced in the copy\n", encoding="utf-8")  # as a command outside the sandbox might
    (copy / "src" / "train.py").write_text("STEPS = 99\n", encoding="utf-8")
    merged, why, refused = copies.merge_into(folder, copy, before)

    assert merged == [] and "the owner has locked" in why and refused == ["models/notes.md"]
    assert (folder / "src" / "train.py").read_text(encoding="utf-8") == "STEPS = 10\n"  # all or nothing, as ever

    copies.discard(copy)

    assert locks.of(copy) == ()


def test_putting_both_sides_work_together_leaves_a_locked_file_as_it_is(home, folder, session):
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["models"])
    copy = home / "copy"
    before = copies.make(folder, copy, keep_base=True)
    (copy / "models" / "notes.md").write_text("forced in the copy\n", encoding="utf-8")
    (copy / "src" / "train.py").write_text("STEPS = 99\n", encoding="utf-8")

    brought, combined, beside = copies.merge_both(folder, copy, before)

    assert brought == ["src/train.py"] and combined == [] and beside == []
    assert (folder / "models" / "notes.md").read_text(encoding="utf-8") == "which run made v1\n"


def test_a_builder_cannot_change_a_locked_file_even_in_its_own_copy(home, folder, session):
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["models"])
    agent = save_agent(session)
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="write_file", arguments={"path": "models/notes.md", "content": "rewritten\n", "overwrite": True})]),
        ModelReply(tool_calls=[ToolCall(id="2", name="write_file", arguments={"path": "src/train.py", "content": "STEPS = 30\n", "overwrite": True})]),
        ModelReply(message="Done."), ModelReply(message="VERDICT: PASS"),
    ])

    async def get_provider(model_id):
        return provider

    team = Team(
        {**TEAM_DEFAULTS, "confirm": False}, run_agent, "Atlas", "gpt-6.2-sol", ["read_file", "write_file"], folder, True, Budget("gpt-6.2-sol"),
        get_provider=get_provider, copies=folders.copies(agent.id, folder),
    )
    answer = asyncio.run(team.assign("train", "Train longer.", ["src/train.py", "models/notes.md"], "", ""))

    assert "merged (src/train.py)" in answer
    assert (folder / "models" / "notes.md").read_text(encoding="utf-8") == "which run made v1\n" and (folder / "src" / "train.py").read_text(encoding="utf-8") == "STEPS = 30\n"
    assert any("locked by the owner" in str(message.get("content")) for message in provider.calls[1])  # the builder was told why, and carried on


def test_going_back_to_a_checkpoint_never_touches_what_is_locked(home, folder, session):
    project = projects.open_folder(session, None, str(folder))
    snapshots = Snapshots(folder, "run", store=home / "store")
    first = snapshots.take("the start")
    (folder / "models" / "notes.md").write_text("the owner's own later note\n", encoding="utf-8")
    (folder / "src" / "train.py").write_text("STEPS = 500\n", encoding="utf-8")
    (folder / "models" / "v2.bin").write_bytes(b"new weights the owner added")
    projects.lock(session, project, ["models"])

    done = snapshots.revert(first)

    assert (folder / "src" / "train.py").read_text(encoding="utf-8") == "STEPS = 10\n"  # the agent's work is undone
    assert (folder / "models" / "notes.md").read_text(encoding="utf-8") == "the owner's own later note\n" and (folder / "models" / "v2.bin").exists()
    assert done["locked"] == 2 and done["restored"] == 1 and done["removed"] == 0


def test_files_copied_in_from_another_run_never_replace_what_is_locked(home, folder, session, tmp_path):
    other = tmp_path / "other"
    (other / "models").mkdir(parents=True)
    (other / "models" / "notes.md").write_text("another agent's idea of the notes\n", encoding="utf-8")
    (other / "src").mkdir()
    (other / "src" / "eval.py").write_text("print('eval')\n", encoding="utf-8")
    snapshots = Snapshots(other, "run", store=home / "store")
    number = snapshots.take("the start")
    projects.lock(session, projects.open_folder(session, None, str(folder)), ["models"])

    copied = forks.export_files(snapshots, number, folder)

    assert copied == 1 and (folder / "src" / "eval.py").exists()
    assert (folder / "models" / "notes.md").read_text(encoding="utf-8") == "which run made v1\n"


# Through the API, and in a real chat.

@pytest.fixture
def provider(session, monkeypatch):
    fake = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def test_a_project_is_opened_agents_let_in_and_files_locked_through_the_api(home, folder, provider, session):
    client = TestClient(app)
    agent = save_agent(session)

    assert client.get("/projects").json() == []
    assert client.post("/projects", json={"path": str(home.parent)}).status_code == 422

    opened = client.post("/projects", json={"path": str(folder)})
    project = opened.json()

    assert opened.status_code == 201 and (project["name"], project["agents"], project["locked"]) == ("lab", [], [])

    path = f"/projects/{project['id']}"

    assert client.put(path, json={"name": "The lab"}).json()["name"] == "The lab"
    assert client.put(f"{path}/agents/{agent.id}").json()["agents"] == [{"id": str(agent.id), "in_use": True}]
    assert client.put(f"{path}/agents/{uuid.uuid4()}").status_code == 404
    assert client.get(f"/agents/{agent.id}/folders").json()["folders"][0]["project_id"] == project["id"]

    assert client.put(f"{path}/locks", json={"paths": ["models", "../elsewhere"]}).status_code == 422
    assert client.put(f"{path}/locks", json={"paths": ["models"]}).json()["locked"] == [{"path": "models", "missing": False}]
    assert client.get(path).json()["locked"] == [{"path": "models", "missing": False}] and locks.of(folder) == ("models",)

    assert client.delete(f"{path}/agents/{agent.id}").json()["agents"] == []
    assert client.delete(f"{path}/agents/{agent.id}").status_code == 404

    opened = client.get(f"{path}/file", params={"path": "src/train.py"}).json()

    assert opened["content"] == "STEPS = 10\n"
    assert client.put(f"{path}/file", json={"path": "src/train.py", "content": "STEPS = 12\n", "version": "stale"}).status_code == 409
    assert client.put(f"{path}/file", json={"path": "src/train.py", "content": "STEPS = 12\n", "version": opened["version"]}).status_code == 200
    assert client.put(f"{path}/file", json={"path": "src/new.py", "content": "", "create": True}).json()["path"] == "src/new.py"
    assert client.put(f"{path}/file", json={"path": "src/new.py", "content": "", "create": True}).status_code == 422
    assert client.get(f"{path}/file", params={"path": "models/v1/weights.bin"}).status_code == 422
    assert client.get(f"{path}/find", params={"query": "train"}).json()["files"] == ["src/train.py"]

    assert client.post(f"{path}/folder", json={"path": "docs"}).status_code == 201 and client.post(f"{path}/folder", json={"path": "docs"}).status_code == 422
    moved = client.post(f"{path}/move", json={"source": "src/new.py", "target": "docs/new.py"}).json()

    assert (moved["from"], moved["to"], moved["project"]["id"]) == ("src/new.py", "docs/new.py", project["id"])
    assert client.post(f"{path}/move", json={"source": "docs/new.py", "target": "../new.py"}).status_code == 422

    gone = client.post(f"{path}/delete", json={"path": "docs"}).json()

    assert not (folder / "docs").exists() and client.post(f"{path}/delete", json={"path": "docs"}).status_code == 422
    assert client.post(f"{path}/restore", json={"id": gone["id"]}).json() == {"path": "docs", "kind": "folder"} and (folder / "docs" / "new.py").exists()
    assert client.post(f"{path}/restore", json={"id": gone["id"]}).status_code == 422

    assert client.get("/settings/code").json()["theme"] == "vs"
    assert client.put("/settings/code", json={"theme": "vs-dark", "font_size": 16}).json() == {"theme": "vs-dark", "font_size": 16, "tab_size": 4, "word_wrap": False, "minimap": True, "autosave": False, "assist_model": "", "suggest": False, "format_on_save": False, "type_checking": "off"}
    assert client.put("/settings/code", json={"theme": "neon"}).status_code == 422 and client.put("/settings/code", json={"font_size": 200}).status_code == 422

    listed = client.get(f"{path}/files", params={"path": "models"}).json()

    assert [(e["name"], e["locked_by"]) for e in listed["entries"]] == [("v1", "models"), ("notes.md", "models")]
    assert client.get(f"{path}/files", params={"path": "../.."}).status_code == 422

    before = everything(folder)

    assert client.delete(path).status_code == 204 and client.get(path).status_code == 404 and client.get("/projects").json() == []
    assert everything(folder) == before and locks.of(folder) == ()


def test_with_sign_in_on_a_project_is_only_its_owners(home, folder, provider, session, monkeypatch):
    from app.auth.sessions import COOKIE, start_session

    monkeypatch.setenv("AUTH", "on")
    joe, sam = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([joe, sam])
    session.commit()
    sams_agent = save_agent(session, owner=sam.id)

    def client(user=None):
        made = TestClient(app)

        if user is not None:
            made.cookies.set(COOKIE, start_session(session, user))

        return made

    assert client().get("/projects").status_code == 401 and client().post("/projects", json={"path": str(folder)}).status_code == 401

    project = client(joe).post("/projects", json={"path": str(folder)}).json()
    path = f"/projects/{project['id']}"

    assert client(sam).get("/projects").json() == [] and client(sam).get(path).status_code == 404
    assert client(sam).put(f"{path}/locks", json={"paths": []}).status_code == 404 and client(sam).delete(path).status_code == 404
    assert client(sam).get(f"{path}/files").status_code == 404 and client().get(f"{path}/files").status_code == 401
    assert client(sam).get(f"{path}/file", params={"path": "src/train.py"}).status_code == 404
    assert client(sam).put(f"{path}/file", json={"path": "src/train.py", "content": "mine now"}).status_code == 404
    assert client(sam).get(f"{path}/find").status_code == 404
    assert client(sam).post(f"{path}/delete", json={"path": "src"}).status_code == 404
    assert client(sam).post(f"{path}/move", json={"source": "src", "target": "mine"}).status_code == 404
    assert client(sam).post(f"{path}/folder", json={"path": "mine"}).status_code == 404
    assert client(joe).put("/settings/code", json={"theme": "vs-dark"}).json()["theme"] == "vs-dark" and client(sam).get("/settings/code").json()["theme"] == "vs"
    assert (folder / "src" / "train.py").read_text(encoding="utf-8") == "STEPS = 10\n"
    assert client(joe).put(f"{path}/agents/{sams_agent.id}").status_code == 404  # not Joe's agent to let in
    assert client(joe).get(path).json()["agents"] == []


def test_an_agent_at_work_is_told_what_is_locked_and_cannot_change_it(home, folder, provider, session):
    project = projects.open_folder(session, None, str(folder))
    agent = save_agent(session, autonomous=True, tools=["read_file", "write_file"])
    projects.let_in(session, project, agent)
    projects.lock(session, project, ["models", "data/frozen"])
    provider.replies = [
        ModelReply(tool_calls=[ToolCall(id="1", name="write_file", arguments={"path": "models/v1/weights.bin", "content": "smaller", "overwrite": True})]),
        ModelReply(message="The weights are locked, so I left them."),
    ]
    before = everything(folder)

    reply = TestClient(app).post("/chat", json={"message": "Shrink the weights.", "agent_id": str(agent.id)})

    assert reply.status_code == 200 and reply.json()["response"] == "The weights are locked, so I left them."
    assert "The owner has locked these paths in this folder: data/frozen, models." in provider.systems[0]
    assert "models/v1/weights.bin is locked by the owner (it is inside models, which is locked)" in str(provider.calls[1][-1]["content"])
    assert everything(folder) == before
