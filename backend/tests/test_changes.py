import uuid

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Agent, RunMessage, RunRecord
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import changes, folders, locks, projects
from app.runtime.snapshots import END_OF_JOB
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from app.tools import file_tools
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
    place = tmp_path / "work" / "site"
    (place / "src").mkdir(parents=True)
    (place / "src" / "app.py").write_text("PORT = 8000\nDEBUG = False\n", encoding="utf-8")
    (place / "src" / "old.py").write_text("print('old')\n", encoding="utf-8")
    (place / "README.md").write_text("# Site\n", encoding="utf-8")
    (place / "logo.bin").write_bytes(b"\x00\x01logo")

    return place.resolve()


@pytest.fixture
def provider(session, monkeypatch):
    fake = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def save_agent(session, name="Atlas", **extra):
    agent = Agent(name=name, description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.", **extra)
    session.add(agent)
    session.commit()

    return agent


class Job:
    """A job as the app would have left it: a run in the project's folder, with a snapshot before each step that changed
    a file and one more when it stopped."""

    def __init__(self, session, project, agent, goal="Build it", status="finished"):
        self.session, self.project, self.place = session, project, projects.Path(project.path)
        self.record = RunRecord(agent_id=agent.id, goal=goal, status=status, folder=project.path)
        session.add(self.record)
        session.commit()
        self.snapshots = changes.snapshots_of(project, self.record)

    def writes(self, path, content):
        self.snapshots.take(f"write_file {path}")
        target = self.place / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content) if isinstance(content, bytes) else target.write_text(content, encoding="utf-8")

        return self

    def deletes(self, path):
        self.snapshots.take(f"run_command rm {path}")
        (self.place / path).unlink()

        return self

    def stops(self):
        self.snapshots.take(END_OF_JOB)

        return self

    def files(self):
        return {item["path"]: item for item in changes.files(self.snapshots, self.record)}


@pytest.fixture
def project(home, folder, session):
    return projects.open_folder(session, None, str(folder))


@pytest.fixture
def agent(session, project):
    made = save_agent(session, autonomous=True, tools=["read_file", "write_file"])
    projects.let_in(session, project, made)

    return made


def states(job):
    return {path: item["state"] for path, item in job.files().items()}


# What a job changed.

def test_a_job_lists_every_file_it_added_changed_and_deleted_with_the_lines(session, project, agent, folder):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\nDEBUG = False\nWORKERS = 2\n").writes("src/new.py", "print('new')\n").deletes("src/old.py").stops()
    found = job.files()

    assert states(job) == {"src/app.py": "changed", "src/new.py": "added", "src/old.py": "deleted"}
    assert (found["src/app.py"]["added"], found["src/app.py"]["removed"]) == (2, 1)
    assert (found["src/new.py"]["added"], found["src/old.py"]["removed"]) == (1, 1)
    assert all(item["text"] and not item["accepted"] and not item["changed_since"] for item in found.values())
    assert changes.waiting(list(found.values())) == 3


def test_a_job_that_changed_nothing_lists_nothing(session, project, agent):
    job = Job(session, project, agent)

    assert job.files() == {} and changes.shown(session, project, job.record)["waiting"] == 0


def test_a_file_is_shown_as_it_was_before_the_job_and_as_it_is_now(session, project, agent):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").writes("src/new.py", "print('new')\n").deletes("src/old.py").stops()

    def shown(path):
        found = changes.file(project, job.record, path)

        return found["before"], found["after"], found["cannot_show"]

    assert shown("src/app.py") == ("PORT = 8000\nDEBUG = False\n", "PORT = 9000\n", None)
    assert shown("src/new.py") == (None, "print('new')\n", None)
    assert shown("src/old.py") == ("print('old')\n", None, None)
    assert changes.file(project, job.record, "src/old.py")["seen"] == "" and len(changes.file(project, job.record, "src/app.py")["seen"]) == 40  # what the file holds now, by name

    with pytest.raises(changes.Refused, match="did not change README.md"):
        changes.file(project, job.record, "README.md")


def test_a_file_that_is_not_text_is_listed_and_not_shown(session, project, agent):
    job = Job(session, project, agent).writes("logo.bin", b"\x00\x02a new logo").stops()

    assert job.files()["logo.bin"]["text"] is False and job.files()["logo.bin"]["state"] == "changed"
    assert changes.file(project, job.record, "logo.bin")["cannot_show"] == "not text"


def test_each_job_shows_its_own_changes_and_not_those_of_the_job_after_it(session, project, agent):
    first = Job(session, project, agent, goal="The port").writes("src/app.py", "PORT = 9000\n").stops()
    second = Job(session, project, agent, goal="The readme").writes("README.md", "# Site\n\nRuns on 9000.\n").stops()

    assert states(first) == {"src/app.py": "changed"} and states(second) == {"README.md": "changed"}
    assert [job["goal"] for job in changes.listing(session, project)] == ["The readme", "The port"]


def test_a_job_still_working_shows_what_it_has_done_so_far(session, project, agent):
    job = Job(session, project, agent, status="running").writes("src/app.py", "PORT = 9000\n")

    assert states(job) == {"src/app.py": "changed"}

    job.writes("src/new.py", "x = 1\n")

    assert states(job) == {"src/app.py": "changed", "src/new.py": "added"}
    assert changes.shown(session, project, job.record)["working"] is True


def test_a_file_changed_again_after_the_job_stopped_says_so(session, project, agent, folder):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").stops()
    (folder / "src" / "app.py").write_text("PORT = 9001\n", encoding="utf-8")  # the owner, afterwards

    assert job.files()["src/app.py"]["changed_since"] is True
    assert changes.file(project, job.record, "src/app.py")["after"] == "PORT = 9001\n"


def test_a_chat_that_changed_nothing_is_not_a_job_to_review_unless_it_is_still_working(session, project, agent):
    Job(session, project, agent, goal="Just a question")
    Job(session, project, agent, goal="At work, nothing yet", status="running")
    Job(session, project, agent, goal="The port").writes("src/app.py", "PORT = 9000\n").stops()

    assert [(job["goal"], len(job["files"])) for job in changes.listing(session, project)] == [("The port", 1), ("At work, nothing yet", 0)]


def test_asking_again_gives_the_same_answer_and_a_new_one_as_soon_as_something_moves(session, project, agent, folder):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").stops()
    first = changes.listing(session, project)

    assert changes.listing(session, project) == first and first[0]["waiting"] == 1

    (folder / "src" / "app.py").write_text("PORT = 8000\nDEBUG = False\n", encoding="utf-8")  # put back by hand

    assert changes.listing(session, project)[0]["files"][0]["state"] == "put back"
    assert job.files()["src/app.py"]["changed_since"] is False  # put back is said once, not twice


# Accepting.

def test_accepting_a_file_marks_it_until_it_changes_again(session, project, agent, folder):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").writes("src/new.py", "x = 1\n").stops()

    changes.accept(session, project, job.record, ["src/app.py"])

    assert job.files()["src/app.py"]["accepted"] is True and job.files()["src/new.py"]["accepted"] is False
    assert changes.shown(session, project, job.record)["waiting"] == 1
    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 9000\n"  # accepting changes nothing on disk

    (folder / "src" / "app.py").write_text("PORT = 9002\n", encoding="utf-8")

    assert job.files()["src/app.py"]["accepted"] is False

    with pytest.raises(changes.Refused, match="did not change README.md"):
        changes.accept(session, project, job.record, ["README.md"])


def test_a_deleted_file_can_be_accepted_too(session, project, agent):
    job = Job(session, project, agent).deletes("src/old.py").stops()

    changes.accept(session, project, job.record, ["src/old.py"])

    assert job.files()["src/old.py"]["accepted"] is True


# Putting back.

def test_rejecting_one_file_puts_it_back_and_leaves_the_rest(session, project, agent, folder):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").writes("src/new.py", "x = 1\n").deletes("src/old.py").stops()

    done = changes.put_back(session, project, job.record, ["src/app.py"])

    assert (done["restored"], done["removed"], done["locked"]) == (1, 0, 0)
    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 8000\nDEBUG = False\n"
    assert (folder / "src" / "new.py").exists() and not (folder / "src" / "old.py").exists()
    assert states(job) == {"src/app.py": "put back", "src/new.py": "added", "src/old.py": "deleted"}
    assert changes.shown(session, project, job.record)["waiting"] == 2


def test_rejecting_a_new_file_removes_it_and_rejecting_a_deleted_one_brings_it_back(session, project, agent, folder):
    job = Job(session, project, agent).writes("src/new.py", "x = 1\n").deletes("src/old.py").stops()

    changes.put_back(session, project, job.record, ["src/new.py", "src/old.py"])

    assert not (folder / "src" / "new.py").exists()
    assert (folder / "src" / "old.py").read_text(encoding="utf-8") == "print('old')\n"
    assert set(states(job).values()) == {"put back"}


def test_putting_a_file_back_can_itself_be_undone(session, project, agent, folder):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").stops()

    done = changes.put_back(session, project, job.record, ["src/app.py"])
    job.snapshots.revert(done["checkpoint"])

    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 9000\n"
    assert states(job) == {"src/app.py": "changed"}  # the job still ends where it stopped, whatever was saved while reviewing


def test_undoing_a_whole_job_puts_back_only_what_that_job_touched(session, project, agent, folder):
    first = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").writes("src/new.py", "x = 1\n").stops()
    Job(session, project, agent).writes("README.md", "# Site, by a later job\n").stops()
    (folder / "notes.txt").write_text("the owner's own\n", encoding="utf-8")

    done = changes.put_back(session, project, first.record)

    assert (done["restored"], done["removed"]) == (1, 1)
    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 8000\nDEBUG = False\n" and not (folder / "src" / "new.py").exists()
    assert (folder / "README.md").read_text(encoding="utf-8") == "# Site, by a later job\n"
    assert (folder / "notes.txt").read_text(encoding="utf-8") == "the owner's own\n"


def test_a_job_still_working_is_not_undone_whole_but_one_file_can_be_put_back(session, project, agent, folder):
    job = Job(session, project, agent, status="running").writes("src/app.py", "PORT = 9000\n").writes("src/new.py", "x = 1\n")

    with pytest.raises(changes.Refused, match="still working"):
        changes.put_back(session, project, job.record)

    changes.put_back(session, project, job.record, ["src/new.py"])

    assert not (folder / "src" / "new.py").exists() and (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 9000\n"


def test_a_file_the_owner_locked_afterwards_is_never_put_back(session, project, agent, folder):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").writes("README.md", "# New\n").stops()
    projects.lock(session, project, ["src"])

    done = changes.put_back(session, project, job.record)

    assert done["locked"] == 1 and job.files()["src/app.py"]["locked_by"] == "src"
    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 9000\n" and (folder / "README.md").read_text(encoding="utf-8") == "# Site\n"


def test_putting_back_forgets_that_the_file_was_accepted(session, project, agent):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").stops()
    changes.accept(session, project, job.record, ["src/app.py"])

    changes.put_back(session, project, job.record, ["src/app.py"])

    assert job.record.reviewed == {} and job.files()["src/app.py"]["accepted"] is False


# Through the API, after a real chat.

def test_a_real_job_is_reviewed_through_the_api(session, project, agent, folder, provider):
    provider.replies = [
        ModelReply(tool_calls=[ToolCall(id="1", name="write_file", arguments={"path": "src/app.py", "content": "PORT = 9000\n", "overwrite": True})]),
        ModelReply(tool_calls=[ToolCall(id="2", name="write_file", arguments={"path": "src/routes.py", "content": "ROUTES = []\n", "overwrite": False})]),
        ModelReply(message="Done."),
    ]
    client = TestClient(app)

    assert client.post("/chat", json={"message": "Move to port 9000 and add routes.", "agent_id": str(agent.id)}).json()["response"] == "Done."

    (folder / "README.md").write_text("# Mine, after the job\n", encoding="utf-8")  # not the job's, so not in its review
    path = f"/projects/{project.id}/jobs"
    jobs = client.get(path).json()

    assert len(jobs) == 1 and (jobs[0]["agent"], jobs[0]["goal"], jobs[0]["status"], jobs[0]["waiting"]) == ("Atlas", "Move to port 9000 and add routes.", "finished", 2)
    assert [(item["path"], item["state"]) for item in jobs[0]["files"]] == [("src/app.py", "changed"), ("src/routes.py", "added")]

    job = f"{path}/{jobs[0]['id']}"

    assert client.get(f"{job}/file", params={"path": "src/app.py"}).json()["before"] == "PORT = 8000\nDEBUG = False\n"
    assert client.get(f"{job}/file", params={"path": "README.md"}).status_code == 422
    assert client.post(f"{job}/accept", json={"paths": ["src/app.py"]}).json()["waiting"] == 1

    rejected = client.post(f"{job}/reject", json={"paths": ["src/routes.py"]}).json()

    assert rejected["done"]["removed"] == 1 and rejected["job"]["waiting"] == 0 and not (folder / "src" / "routes.py").exists()

    undone = client.post(f"{job}/undo").json()

    assert [item["state"] for item in undone["job"]["files"]] == ["put back", "put back"]
    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 8000\nDEBUG = False\n"
    assert (folder / "README.md").read_text(encoding="utf-8") == "# Mine, after the job\n"


def test_a_job_is_only_found_in_its_own_project(session, project, agent, folder, provider, tmp_path):
    other = tmp_path / "work" / "other"
    other.mkdir()
    elsewhere = projects.open_folder(session, None, str(other))
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\n").stops()
    client = TestClient(app)

    assert client.get(f"/projects/{elsewhere.id}/jobs").json() == []
    assert client.post(f"/projects/{elsewhere.id}/jobs/{job.record.id}/undo").status_code == 404
    assert client.get(f"/projects/{project.id}/jobs/{uuid.uuid4()}/file", params={"path": "src/app.py"}).status_code == 404
    assert client.post(f"/projects/{project.id}/jobs/{job.record.id}/accept", json={"paths": []}).status_code == 422
    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 9000\n"


# The lines an agent changed, for the editor to mark.

TEN = "".join(f"line {number}\n" for number in range(1, 11))


def test_the_lines_a_job_added_or_changed_are_marked_and_where_it_took_lines_out(session, project, agent, folder):
    (folder / "ten.txt").write_text(TEN, encoding="utf-8")
    changed = TEN.replace("line 2\n", "line two\n").replace("line 5\nline 6\n", "").replace("line 9\n", "line 9\nnew a\nnew b\n")
    job = Job(session, project, agent, status="running").writes("ten.txt", changed)

    found = changes.marks(session, project, "ten.txt")

    assert found == {"job_id": str(job.record.id), "agent": "Atlas", "working": True, "lines": [[2, 2], [8, 9]], "removed_after": [4]}
    assert changes.marks(session, project, "src/app.py") is None  # no job touched it


def test_a_file_stops_being_marked_once_it_is_accepted_or_put_back(session, project, agent):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\nDEBUG = False\n").stops()

    assert changes.marks(session, project, "src/app.py")["lines"] == [[1, 1]]

    changes.accept(session, project, job.record, ["src/app.py"])

    assert changes.marks(session, project, "src/app.py") is None


def test_the_marks_are_those_of_the_newest_job_that_has_the_file_waiting(session, project, agent):
    Job(session, project, agent).writes("src/app.py", "PORT = 9000\nDEBUG = False\n").stops()
    second = Job(session, project, agent).writes("src/app.py", "PORT = 9000\nDEBUG = True\n").stops()

    assert changes.marks(session, project, "src/app.py") == {"job_id": str(second.record.id), "agent": "Atlas", "working": False, "lines": [[2, 2]], "removed_after": []}


# Putting back one block.

def block(session, project, job, path, was, now):
    changes.put_back_block(session, project, job.record, path, changes.file(project, job.record, path)["seen"], was, now)


def test_one_changed_block_is_put_back_and_the_rest_of_the_file_is_left(session, project, agent, folder):
    (folder / "ten.txt").write_text(TEN, encoding="utf-8")
    job = Job(session, project, agent).writes("ten.txt", TEN.replace("line 2\n", "line two\n").replace("line 9\n", "line nine\n")).stops()

    block(session, project, job, "ten.txt", (2, 2), (2, 2))

    assert (folder / "ten.txt").read_text(encoding="utf-8") == TEN.replace("line 9\n", "line nine\n")
    assert job.files()["ten.txt"]["state"] == "changed"  # the other block is still the job's


def test_a_block_the_job_added_is_taken_out_and_one_it_removed_is_brought_back(session, project, agent, folder):
    (folder / "ten.txt").write_text(TEN, encoding="utf-8")
    job = Job(session, project, agent).writes("ten.txt", TEN.replace("line 3\n", "line 3\nextra a\nextra b\n").replace("line 7\nline 8\n", "")).stops()

    block(session, project, job, "ten.txt", (3, 0), (4, 5))  # added after line 3 of before: lines 4 and 5 now

    assert "extra" not in (folder / "ten.txt").read_text(encoding="utf-8")

    block(session, project, job, "ten.txt", (7, 8), (6, 0))  # lines 7 and 8 of before, gone after line 6 now

    assert (folder / "ten.txt").read_text(encoding="utf-8") == TEN and job.files()["ten.txt"]["state"] == "put back"


def test_a_block_is_not_put_back_into_a_file_that_changed_since_it_was_shown_or_is_locked(session, project, agent, folder):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\nDEBUG = False\n").stops()
    seen = changes.file(project, job.record, "src/app.py")["seen"]
    (folder / "src" / "app.py").write_text("PORT = 9001\nDEBUG = False\n", encoding="utf-8")

    with pytest.raises(changes.Refused, match="changed since it was shown"):
        changes.put_back_block(session, project, job.record, "src/app.py", seen, (1, 1), (1, 1))

    projects.lock(session, project, ["src"])

    with pytest.raises(changes.Refused, match="locked"):
        block(session, project, job, "src/app.py", (1, 1), (1, 1))

    with pytest.raises(changes.Refused, match="did not change README.md"):
        changes.put_back_block(session, project, job.record, "README.md", "", (1, 1), (1, 1))

    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 9001\nDEBUG = False\n"


def test_putting_back_a_block_can_be_undone_and_keeps_windows_line_endings(session, project, agent, folder):
    (folder / "win.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    job = Job(session, project, agent).writes("win.txt", b"one\r\nTWO\r\nthree\r\nfour\r\n").stops()

    block(session, project, job, "win.txt", (2, 2), (2, 2))

    assert (folder / "win.txt").read_bytes() == b"one\r\ntwo\r\nthree\r\nfour\r\n"

    job.snapshots.revert(job.snapshots.numbers()[-1]["number"])

    assert (folder / "win.txt").read_bytes() == b"one\r\nTWO\r\nthree\r\nfour\r\n"


# Every step of a job.

def test_the_steps_of_a_job_say_what_it_used_what_it_was_given_and_what_came_back(session, project, agent):
    job = Job(session, project, agent)
    said = [
        {"role": "user", "content": "Move to port 9000."},
        {"role": "assistant", "content": "I will read it first.", "tool_calls": [{"id": "a", "name": "read_file", "arguments": {"path": "src/app.py"}}]},
        {"role": "tool", "tool_call_id": "a", "content": "PORT = 8000"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "b", "name": "run_command", "arguments": {"command": "pytest -q"}}, {"id": "c", "name": "write_file", "arguments": {"path": "x.py", "content": "x"}}]},
        {"role": "tool", "tool_call_id": "b", "content": "Exit code 1.\n1 failed"},
        {"role": "assistant", "content": "Done."},
    ]
    session.add_all(RunMessage(run_id=job.record.id, seq=number, data=data) for number, data in enumerate(said))
    session.commit()

    found = changes.steps(session, job.record)

    assert [(step["kind"], step.get("tool"), step.get("status")) for step in found] == [
        ("say", None, None), ("tool", "read_file", "ok"), ("tool", "run_command", "exited"), ("tool", "write_file", "running"), ("say", None, None),
    ]
    assert (found[1]["detail"], found[1]["arguments"], found[1]["result"]) == ("src/app.py", {"path": "src/app.py"}, "PORT = 8000")
    assert (found[2]["note"], found[2]["result"]) == ("exit 1", "Exit code 1.\n1 failed") and found[3]["result"] is None


def test_marks_blocks_and_steps_through_the_api(session, project, agent, folder, provider):
    job = Job(session, project, agent).writes("src/app.py", "PORT = 9000\nDEBUG = False\n").stops()
    session.add(RunMessage(run_id=job.record.id, seq=0, data={"role": "assistant", "content": "Done."}))
    session.commit()
    client = TestClient(app)
    path = f"/projects/{project.id}"

    assert client.get(f"{path}/marks", params={"path": "src/app.py"}).json()["lines"] == [[1, 1]]
    assert client.get(f"{path}/marks", params={"path": "README.md"}).json() is None
    assert client.get(f"{path}/jobs/{job.record.id}/steps").json() == [{"kind": "say", "seq": 0, "text": "Done."}]

    seen = client.get(f"{path}/jobs/{job.record.id}/file", params={"path": "src/app.py"}).json()["seen"]

    assert client.post(f"{path}/jobs/{job.record.id}/reject-block", json={"path": "src/app.py", "seen": "stale", "was": [1, 1], "now": [1, 1]}).status_code == 422

    after = client.post(f"{path}/jobs/{job.record.id}/reject-block", json={"path": "src/app.py", "seen": seen, "was": [1, 1], "now": [1, 1]}).json()

    assert after["files"][0]["state"] == "put back" and (folder / "src" / "app.py").read_text(encoding="utf-8") == "PORT = 8000\nDEBUG = False\n"


# ---- an agent is told what the owner removed, so it does not put it back ----

def test_an_agent_is_told_what_the_owner_removed_and_changed_since_it_last_worked(session, project, agent, folder):
    Job(session, project, agent, status="finished").writes("src/app.py", "PORT = 8000\nDEBUG = False\nTRACKING = True\nBANNER = 'hello'\n").writes("src/extra.py", "x = 1\n").stops()

    assert changes.since_agent_worked(session, project, agent.id) == ""  # nothing has changed since it stopped

    (folder / "src" / "app.py").write_text("PORT = 8000\nDEBUG = False\n", encoding="utf-8")  # the owner takes two lines out
    (folder / "src" / "extra.py").unlink()
    (folder / "notes.md").write_text("mine\n", encoding="utf-8")

    note = changes.since_agent_worked(session, project, agent.id)

    assert "Do not put back anything listed here as removed" in note and "read a file again before you change it" in note
    assert "- src/app.py: they changed it, and removed these lines:\n    TRACKING = True\n    BANNER = 'hello'" in note
    assert "- src/extra.py: they deleted this file. Do not make it again." in note and "- notes.md: they added this file." in note


def test_a_change_of_the_agents_that_the_owner_put_back_is_told_the_same_way(session, project, agent, folder):
    job = Job(session, project, agent, status="finished").writes("src/app.py", "PORT = 9000\nDEBUG = False\nNEW = 1\n").stops()

    changes.put_back(session, project, job.record, ["src/app.py"])

    note = changes.since_agent_worked(session, project, agent.id)

    assert "- src/app.py: they changed it, and removed these lines:" in note and "    NEW = 1" in note


def test_an_agent_that_has_not_worked_here_or_changed_nothing_is_told_nothing(session, project, agent, folder):
    assert changes.since_agent_worked(session, project, agent.id) == ""

    Job(session, project, agent, status="finished")  # a chat that changed nothing
    (folder / "README.md").write_text("# Mine\n", encoding="utf-8")

    assert changes.since_agent_worked(session, project, agent.id) == ""


def test_the_note_about_what_the_owner_removed_reaches_the_agent_with_its_next_message(session, project, agent, folder, provider):
    Job(session, project, agent, status="finished").writes("src/app.py", "PORT = 8000\nDEBUG = False\nTRACKING = True\n").stops()
    (folder / "src" / "app.py").write_text("PORT = 8000\nDEBUG = False\n", encoding="utf-8")
    provider.replies.append(ModelReply(message="Understood."))

    reply = TestClient(app).post("/chat", json={"message": "Add a health route", "agent_id": str(agent.id), "folder": str(folder)})

    assert reply.status_code == 200
    assert "they changed it, and removed these lines:\n    TRACKING = True" in provider.systems[0]
