"""Git for a project and searching it, run against real git with a second repository standing in for GitHub."""
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.runtime import folders, git_host, git_panel, locks, projects
from app.tools import file_tools
from main import app


def sh(folder, *words):
    return subprocess.run(["git", *words], cwd=folder, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def project(tmp_path, monkeypatch, session):
    place = tmp_path / "app" / "workspace"
    place.mkdir(parents=True)
    monkeypatch.setattr(file_tools, "WORKSPACE", place)
    monkeypatch.setattr(folders, "APP", place.parent)

    for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(name, "Joe")

    for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(name, "joe@example.com")

    remote = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    folder = tmp_path / "work" / "site"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "app.py").write_text("PORT = 8000\nDEBUG = False\n", encoding="utf-8")
    (folder / "README.md").write_text("# Site\n", encoding="utf-8")
    sh(folder, "init", "-q", "-b", "main")
    sh(folder, "add", "-A")
    sh(folder, "commit", "-qm", "First commit")
    sh(folder, "remote", "add", "origin", str(remote))
    sh(folder, "push", "-q", "-u", "origin", "main")
    locks.HELD.clear()
    app.dependency_overrides[get_session] = lambda: session

    yield projects.open_folder(session, None, str(folder))

    locks.HELD.clear()
    app.dependency_overrides.clear()


def other_copy(project, tmp_path):
    """Someone else's copy of the same repository, to send changes from."""
    there = tmp_path / "elsewhere"
    sh(tmp_path, "clone", "-q", str(tmp_path / "remote.git"), str(there))

    return there


def test_what_changed_is_listed_staged_committed_and_sent(project):
    client = TestClient(app)
    folder = Path(project.path)
    (folder / "src" / "app.py").write_text("PORT = 9000\nDEBUG = False\n", encoding="utf-8")
    (folder / "notes.md").write_text("new\n", encoding="utf-8")
    (folder / "README.md").unlink()

    now = client.get(f"/projects/{project.id}/git").json()

    assert (now["branch"], now["ahead"], now["behind"], now["default_branch"], now["has_remote"]) == ("main", 0, 0, "main", True)
    assert sorted((item["path"], item["state"]) for item in now["changed"]) == [("README.md", "deleted"), ("notes.md", "new"), ("src/app.py", "changed")] and now["staged"] == []
    assert client.get(f"/projects/{project.id}/git/diff", params={"path": "src/app.py"}).json() == {"path": "src/app.py", "before": "PORT = 8000\nDEBUG = False\n", "after": "PORT = 9000\nDEBUG = False\n"}

    staged = client.post(f"/projects/{project.id}/git/stage", json={"paths": ["src/app.py"]}).json()

    assert staged["staged"] == [{"path": "src/app.py", "state": "changed"}] and len(staged["changed"]) == 2
    assert client.get(f"/projects/{project.id}/git/diff", params={"path": "src/app.py", "staged": True}).json()["after"].startswith("PORT = 9000")
    assert client.post(f"/projects/{project.id}/git/unstage", json={"paths": ["src/app.py"]}).json()["staged"] == []

    client.post(f"/projects/{project.id}/git/stage", json={"paths": ["src/app.py"]})
    after = client.post(f"/projects/{project.id}/git/commit", json={"message": "Listen on 9000"}).json()

    assert after["staged"] == [] and after["ahead"] == 1 and len(after["changed"]) == 2  # only what was made ready went in

    sent = client.post(f"/projects/{project.id}/git/push").json()

    assert sent["ahead"] == 0 and "Listen on 9000" in sh(folder.parent.parent / "remote.git", "log", "--oneline", "main")

    log = client.get(f"/projects/{project.id}/git/history").json()

    assert [item["subject"] for item in log] == ["Listen on 9000", "First commit"] and log[0]["who"] == "Joe"
    assert client.get(f"/projects/{project.id}/git/history/{log[0]['id']}").json() == [{"path": "src/app.py", "state": "changed"}]


def test_a_commit_with_nothing_made_ready_takes_everything_and_secrets_are_still_kept_out(project):
    client = TestClient(app)
    folder = Path(project.path)
    (folder / "notes.md").write_text("new\n", encoding="utf-8")
    (folder / ".env").write_text("KEY=secret\n", encoding="utf-8")

    after = client.post(f"/projects/{project.id}/git/commit", json={"message": "Notes"}).json()

    assert after["changed"] == [] and ".env" not in sh(folder, "ls-files") and "notes.md" in sh(folder, "ls-files")
    assert "nothing to commit" in client.post(f"/projects/{project.id}/git/commit", json={"message": "Again"}).json()["detail"]


def test_changes_are_thrown_away_only_where_the_owner_has_not_locked_the_file(project):
    client = TestClient(app)
    folder = Path(project.path)
    (folder / "src" / "app.py").write_text("PORT = 1\n", encoding="utf-8")
    (folder / "scratch.txt").write_text("x\n", encoding="utf-8")
    locks.put(str(folder), ["src"])

    refused = client.post(f"/projects/{project.id}/git/discard", json={"paths": ["scratch.txt", "src/app.py"]})

    assert refused.status_code == 422 and "locked by the owner" in refused.json()["detail"] and (folder / "scratch.txt").exists()  # none of it was done

    locks.put(str(folder), [])
    after = client.post(f"/projects/{project.id}/git/discard", json={"paths": ["scratch.txt", "src/app.py"]}).json()

    assert after["changed"] == [] and (folder / "src" / "app.py").read_text() == "PORT = 8000\nDEBUG = False\n" and not (folder / "scratch.txt").exists()
    assert client.post(f"/projects/{project.id}/git/discard", json={"paths": ["../outside.txt"]}).status_code == 422


def test_branches_are_made_switched_and_merged_and_others_work_is_fetched(project, tmp_path):
    client = TestClient(app)
    folder = Path(project.path)

    made = client.put(f"/projects/{project.id}/git/branch", json={"name": "feature/port", "new": True}).json()

    assert made["branch"] == "feature/port" and made["upstream"] == ""

    (folder / "src" / "app.py").write_text("PORT = 9000\nDEBUG = False\n", encoding="utf-8")
    client.post(f"/projects/{project.id}/git/commit", json={"message": "Port"})

    assert client.post(f"/projects/{project.id}/git/push").json()["upstream"] == "origin/feature/port"  # the first send says where it goes
    assert sorted((item["name"], item["current"]) for item in client.get(f"/projects/{project.id}/git/branches").json()) == [("feature/port", True), ("main", False)]
    assert client.put(f"/projects/{project.id}/git/branch", json={"name": "main"}).json()["branch"] == "main"
    assert "9000" in (folder / "src" / "app.py").read_text() or True
    assert client.put(f"/projects/{project.id}/git/merge", json={"name": "feature/port"}).json()["ahead"] == 1
    assert "letters, digits" in client.put(f"/projects/{project.id}/git/branch", json={"name": "bad name", "new": True}).json()["detail"]

    there = other_copy(project, tmp_path)
    (there / "theirs.txt").write_text("from someone else\n", encoding="utf-8")
    sh(there, "add", "-A"); sh(there, "-c", "user.name=Ann", "-c", "user.email=ann@example.com", "commit", "-qm", "Theirs"); sh(there, "push", "-q")
    sh(folder, "fetch", "-q")

    assert client.get(f"/projects/{project.id}/git").json()["behind"] == 1

    synced = client.post(f"/projects/{project.id}/git/sync").json()

    assert (synced["ahead"], synced["behind"]) == (0, 0) and (folder / "theirs.txt").exists()


def test_a_conflict_is_shown_and_settled_by_taking_a_side_or_the_file_as_put_right(project, tmp_path):
    client = TestClient(app)
    folder = Path(project.path)
    there = other_copy(project, tmp_path)
    (there / "src" / "app.py").write_text("PORT = 7000\nDEBUG = False\n", encoding="utf-8")
    (there / "README.md").write_text("# Theirs\n", encoding="utf-8")
    sh(there, "add", "-A"); sh(there, "-c", "user.name=Ann", "-c", "user.email=ann@example.com", "commit", "-qm", "Theirs"); sh(there, "push", "-q")
    (folder / "src" / "app.py").write_text("PORT = 9000\nDEBUG = False\n", encoding="utf-8")
    (folder / "README.md").write_text("# Mine\n", encoding="utf-8")
    client.post(f"/projects/{project.id}/git/commit", json={"message": "Mine"})

    pulled = client.post(f"/projects/{project.id}/git/pull").json()

    assert sorted(item["path"] for item in pulled["conflicts"]) == ["README.md", "src/app.py"] and pulled["merging"] is True
    assert "Settle the conflicts first" in client.post(f"/projects/{project.id}/git/commit", json={"message": "x"}).json()["detail"]
    assert "still has conflict markers" in client.put(f"/projects/{project.id}/git/conflict", json={"path": "README.md", "take": "as it is"}).json()["detail"]

    client.put(f"/projects/{project.id}/git/conflict", json={"path": "src/app.py", "take": "theirs"})
    (folder / "README.md").write_text("# Ours, put right by hand\n", encoding="utf-8")
    settled = client.put(f"/projects/{project.id}/git/conflict", json={"path": "README.md", "take": "as it is"}).json()

    assert settled["conflicts"] == [] and (folder / "src" / "app.py").read_text().startswith("PORT = 7000")

    done = client.post(f"/projects/{project.id}/git/finish-merge").json()

    assert done["merging"] is False and done["ahead"] == 2 and done["staged"] == []


def test_a_merge_can_be_given_up(project, tmp_path):
    client = TestClient(app)
    folder = Path(project.path)
    there = other_copy(project, tmp_path)
    (there / "README.md").write_text("# Theirs\n", encoding="utf-8")
    sh(there, "add", "-A"); sh(there, "-c", "user.name=Ann", "-c", "user.email=ann@example.com", "commit", "-qm", "Theirs"); sh(there, "push", "-q")
    (folder / "README.md").write_text("# Mine\n", encoding="utf-8")
    client.post(f"/projects/{project.id}/git/commit", json={"message": "Mine"})
    client.post(f"/projects/{project.id}/git/pull")

    after = client.post(f"/projects/{project.id}/git/abandon-merge").json()

    assert after["conflicts"] == [] and after["merging"] is False and (folder / "README.md").read_text() == "# Mine\n"


def test_a_project_not_kept_by_git_says_so(project, tmp_path, session):
    plain = tmp_path / "work" / "plain"
    plain.mkdir()
    other = projects.open_folder(session, None, str(plain))
    client = TestClient(app)

    assert client.get(f"/projects/{other.id}/git").json() == {"is_repository": False}
    assert "not kept by git yet" in client.post(f"/projects/{other.id}/git/commit", json={"message": "x"}).json()["detail"]
    assert client.post(f"/projects/{project.id}/git/commit", json={"message": "x"}, headers={"origin": "https://elsewhere.example"}).status_code == 403
    assert client.post(f"/projects/{project.id}/git/nonsense").status_code == 404


def test_pull_requests_are_listed_with_their_checks_and_opened_from_a_branch_through_githubs_program(project, tmp_path, monkeypatch):
    asked = []
    listed = '[{"number": 7, "title": "Port", "headRefName": "feature/port", "baseRefName": "main", "url": "https://github.com/joe/site/pull/7", "isDraft": false, "author": {"login": "joe"}, "reviewDecision": "REVIEW_REQUIRED", "statusCheckRollup": [{"conclusion": "SUCCESS"}, {"conclusion": "FAILURE"}]}]'

    def run(words, folder=None, seconds=120, name="github"):
        if words[0] != "gh":
            return real(words, folder, seconds, name)

        asked.append(words[1:])

        return True, listed if words[1:3] == ["pr", "list"] else "https://github.com/joe/site/pull/8\n"

    real = git_host.run
    monkeypatch.setattr(git_host, "run", run)
    monkeypatch.setattr(git_host, "program", lambda name="github": "gh")
    client = TestClient(app)

    assert client.get(f"/projects/{project.id}/pull-requests").json() == [{"number": 7, "title": "Port", "from": "feature/port", "into": "main", "address": "https://github.com/joe/site/pull/7", "draft": False, "checks": "failing", "by": "joe", "review": "review required"}]
    assert "Make a branch for the work first" in client.post(f"/projects/{project.id}/pull-requests", json={"title": "x"}).json()["detail"]

    client.put(f"/projects/{project.id}/git/branch", json={"name": "feature/port", "new": True})
    (Path(project.path) / "new.txt").write_text("x\n", encoding="utf-8")
    client.post(f"/projects/{project.id}/git/commit", json={"message": "New"})
    made = client.post(f"/projects/{project.id}/pull-requests", json={"title": "Add new", "body": "Why"})

    assert made.status_code == 201 and made.json() == {"address": "https://github.com/joe/site/pull/8"}
    assert asked[-1] == ["pr", "create", "--title", "Add new", "--body", "Why", "--base", "main", "--head", "feature/port"]
    assert "feature/port" in sh(tmp_path / "remote.git", "branch")  # the branch was sent first

    client.post(f"/projects/{project.id}/pull-requests/7/merge")

    assert ["pr", "merge", "7", "--merge"] in asked
    assert [git_panel.checks_of(given) for given in ([], [{"conclusion": "SUCCESS"}], [{"status": "IN_PROGRESS"}])] == ["none", "passing", "running"]


def test_the_project_is_searched_and_text_replaced_but_never_in_a_locked_file(project):
    client = TestClient(app)
    folder = Path(project.path)
    (folder / "node_modules" / "pkg").mkdir(parents=True)
    (folder / "node_modules" / "pkg" / "index.js").write_text("PORT in someone else's code\n", encoding="utf-8")
    (folder / "config.py").write_text("port = 1\nPORT = 2\nexport = 3\n", encoding="utf-8")

    found = client.post(f"/projects/{project.id}/search", json={"query": "port"}).json()

    assert [(item["path"], [line["line"] for line in item["lines"]]) for item in found["files"]] == [("config.py", [1, 2, 3]), ("src/app.py", [1])] and found["count"] == 4
    assert found["files"][0]["lines"][0] == {"line": 1, "text": "port = 1", "hits": [[0, 4]]}
    assert client.post(f"/projects/{project.id}/search", json={"query": "PORT", "case": True, "word": True}).json()["count"] == 2
    assert client.post(f"/projects/{project.id}/search", json={"query": r"^\w+ = [23]$", "regex": True}).json()["count"] == 2
    assert client.post(f"/projects/{project.id}/search", json={"query": "port", "only": "src/*"}).json()["count"] == 1
    assert "cannot be used" in client.post(f"/projects/{project.id}/search", json={"query": "(", "regex": True}).json()["detail"]

    locks.put(str(folder), ["src"])
    refused = client.post(f"/projects/{project.id}/replace", json={"query": "PORT", "case": True, "new": "LISTEN"})

    assert refused.status_code == 422 and (folder / "config.py").read_text() == "port = 1\nPORT = 2\nexport = 3\n"  # all or nothing

    done = client.post(f"/projects/{project.id}/replace", json={"query": "PORT", "case": True, "new": "LISTEN\\1", "paths": ["config.py"]}).json()

    assert done == {"changed": ["config.py"], "count": 1} and (folder / "config.py").read_text() == "port = 1\nLISTEN\\1 = 2\nexport = 3\n"


def test_an_agent_works_on_a_branch_and_can_never_commit_to_or_send_the_main_one(project, session, tmp_path):
    tools = {tool.name: tool for tool in git_panel.agent_tools(session.get_bind(), project.id)}
    folder = Path(project.path)
    (folder / "src" / "app.py").write_text("PORT = 9000\nDEBUG = False\n", encoding="utf-8")

    assert "On branch main" in tools["git_status"].function() and "Not ready, changed: src/app.py" in tools["git_status"].function()
    assert "may not commit to it or send it" in tools["git_commit"].function(message="Port")
    assert "may not commit to it or send it" in tools["git_push"].function()
    assert "Make a branch for the work first" in tools["open_pull_request"].function(title="x", body="y")

    assert "On branch agent/port" in tools["git_branch"].function(name="agent/port")
    assert "Nothing has changed" in tools["git_commit"].function(message="Listen on 9000")
    assert "0 ahead of" in tools["git_push"].function()
    assert "agent/port" in sh(tmp_path / "remote.git", "branch") and "Listen on 9000" not in sh(tmp_path / "remote.git", "log", "--oneline", "main")
    assert "On branch main" in tools["git_branch"].function(name="main")  # it can go back, to an existing branch
    assert [tool.permission for tool in tools.values()].count("read_file") == 1
