"""Signing in to GitHub once for the app, putting a project there and bringing one down."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.runtime import folders, git_host, projects
from app.tools import file_tools
from main import app
from tests.test_servers import wait_for

# A stand-in for GitHub's own program. It keeps who is signed in in a file, writes down what it was asked, and does
# just enough of each thing for the app's side to be tested: it never reaches GitHub.
STAND_IN = r'''
import json, os, subprocess, sys, time
home = os.environ["STAND_IN_HOME"]
args = sys.argv[1:]
open(os.path.join(home, "asked.jsonl"), "a").write(json.dumps({"args": args, "cwd": os.getcwd(), "token": os.environ.get("GITHUB_TOKEN", "")}) + "\n")
who = os.path.join(home, "who")
if args[:2] == ["api", "user"]:
    if not os.path.exists(who): sys.stderr.write("not logged in"); sys.exit(1)
    print(open(who).read())
elif args[:2] == ["auth", "login"]:
    print("! First copy your one-time code: AB12-CD34"); print("Open this URL to continue in your web browser: https://github.com/login/device"); sys.stdout.flush()
    for _ in range(200):
        if os.path.exists(os.path.join(home, "approved")): break
        time.sleep(0.05)
    else: sys.exit(1)
    open(who, "w").write("joe"); print("Authentication complete.")
elif args[:2] == ["auth", "logout"]:
    os.path.exists(who) and os.remove(who)
elif args[:2] == ["repo", "list"]:
    print(json.dumps([{"nameWithOwner": "joe/site", "isPrivate": True, "description": None, "updatedAt": "2026-12-01T00:00:00Z", "url": "https://github.com/joe/site"}]))
elif args[:2] == ["repo", "create"]:
    if args[2] == "taken": sys.stderr.write("GraphQL: Name already exists on this account (createRepository)"); sys.exit(1)
    subprocess.run(["git", "remote", "add", "origin", f"https://github.com/joe/{args[2]}.git"], check=True)
elif args[:2] == ["repo", "clone"]:
    os.makedirs(args[3]); subprocess.run(["git", "init", "-q", args[3]], check=True); open(os.path.join(args[3], "README.md"), "w").write("# cloned")
'''


@pytest.fixture
def hub(tmp_path, monkeypatch):
    home = tmp_path / "hub"
    home.mkdir()
    script = home / "gh.py"
    script.write_text(STAND_IN, encoding="utf-8")
    runner = home / "gh"
    runner.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    runner.chmod(0o755)
    monkeypatch.setenv("STAND_IN_HOME", str(home))
    monkeypatch.setenv("GITHUB_TOKEN", "this-apps-cut-down-token")
    monkeypatch.setattr(git_host, "program", lambda name="github": str(runner))
    monkeypatch.setattr(git_host, "CODE_SECONDS", 5)
    git_host.known.clear()
    git_host.signing.clear()

    yield home

    for state in git_host.signing.values():
        state["process"].kill()

    git_host.known.clear()
    app.dependency_overrides.clear()


@pytest.fixture
def project(tmp_path, monkeypatch, session):
    place = tmp_path / "app" / "workspace"
    place.mkdir(parents=True)
    monkeypatch.setattr(file_tools, "WORKSPACE", place)
    monkeypatch.setattr(folders, "APP", place.parent)
    folder = tmp_path / "work" / "site"
    folder.mkdir(parents=True)
    (folder / "main.py").write_text("print(1)\n", encoding="utf-8")
    (folder / ".env").write_text("SECRET=do-not-send\n", encoding="utf-8")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Joe"); monkeypatch.setenv("GIT_AUTHOR_EMAIL", "joe@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Joe"); monkeypatch.setenv("GIT_COMMITTER_EMAIL", "joe@example.com")
    app.dependency_overrides[get_session] = lambda: session

    return projects.open_folder(session, None, str(folder))


def asked(hub):
    return [json.loads(line) for line in (hub / "asked.jsonl").read_text().splitlines()]


def signed_in(hub):
    (hub / "who").write_text("joe")
    git_host.known.clear()


def test_signing_in_shows_a_short_code_to_approve_on_github_and_then_the_app_is_signed_in(hub):
    client = TestClient(app)

    assert client.get("/github").json() == {"host": "github", "title": "GitHub", "installed": True, "signed_in": False, "login": "", "install": git_host.HOSTS["github"]["install"].get(os.name, "")}

    begun = client.post("/github/sign-in")

    assert begun.status_code == 200 and begun.json() == {"code": "AB12-CD34", "address": "https://github.com/login/device"}
    assert client.get("/github", params={"fresh": True}).json()["signed_in"] is False  # not until it is approved on GitHub

    (hub / "approved").write_text("")  # the owner approves the code on GitHub

    assert wait_for(lambda: client.get("/github", params={"fresh": True}).json()["login"] == "joe")
    assert wait_for(lambda: ["auth", "setup-git"] in [item["args"] for item in asked(hub)])  # git itself now pushes as the same person
    assert all(item["token"] == "" for item in asked(hub))  # never as this app's own cut-down token

    assert client.post("/github/sign-out").json()["signed_in"] is False


def test_without_githubs_program_it_says_how_to_install_it(hub, monkeypatch):
    monkeypatch.setattr(git_host, "program", lambda name="github": None)
    client = TestClient(app)

    assert client.get("/github", params={"fresh": True}).json()["installed"] is False
    assert client.post("/github/sign-in").status_code == 422 and "Install it first" in client.post("/github/sign-in").json()["detail"]


def test_a_project_is_put_on_github_private_with_its_secret_files_kept_out(hub, project):
    signed_in(hub)
    client = TestClient(app)
    folder = Path(project.path)

    assert client.get(f"/projects/{project.id}/github").json() == {"is_repository": False, "remote": "", "name": ""}

    made = client.post(f"/projects/{project.id}/github", json={"name": "site"})

    assert made.status_code == 200, made.text
    assert made.json()["name"] == "joe/site" and made.json()["address"] == "https://github.com/joe/site" and made.json()["private"] is True and made.json()["kept_out"] == [".env"]
    assert next(item["args"] for item in asked(hub) if item["args"][:2] == ["repo", "create"]) == ["repo", "create", "site", "--private", "--source", ".", "--remote", "origin", "--push"]

    saved = subprocess.run(["git", "ls-files"], cwd=folder, capture_output=True, text=True).stdout.split()

    assert "main.py" in saved and ".gitignore" in saved and ".env" not in saved and (folder / ".env").is_file()  # still on disk, never sent
    assert client.post(f"/projects/{project.id}/github", json={"name": "again"}).status_code == 422  # it is already there


def test_publishing_is_refused_with_the_reason_when_not_signed_in_or_the_name_is_taken_or_wrong(hub, project):
    client = TestClient(app)

    assert "Sign in to GitHub first" in client.post(f"/projects/{project.id}/github", json={"name": "site"}).json()["detail"]

    signed_in(hub)

    assert "Name already exists on this account" in client.post(f"/projects/{project.id}/github", json={"name": "taken", "private": False}).json()["detail"]
    assert "letters, digits" in client.post(f"/projects/{project.id}/github", json={"name": "bad name!"}).json()["detail"]
    assert client.post(f"/projects/{project.id}/github", json={"name": "site"}, headers={"origin": "https://elsewhere.example"}).status_code == 403


def test_a_repository_is_listed_brought_down_and_opened_as_a_project(hub, project, tmp_path):
    signed_in(hub)
    client = TestClient(app)
    into = tmp_path / "work"

    assert client.get("/github/repositories").json() == [{"name": "joe/site", "private": True, "about": "", "updated": "2026-12-01T00:00:00Z", "address": "https://github.com/joe/site"}]

    made = client.post("/github/clone", json={"repo": "joe/other", "where": str(into)})

    assert made.status_code == 201 and made.json()["name"] == "other" and (into / "other" / "README.md").is_file()
    assert "already a folder named site" in client.post("/github/clone", json={"repo": "joe/site", "where": str(into)}).json()["detail"]
    assert "owner/name" in client.post("/github/clone", json={"repo": "not a repo", "where": str(into)}).json()["detail"]


def test_an_agent_puts_the_project_on_github_only_with_the_owners_yes(hub, project, session):
    signed_in(hub)
    tool = git_host.agent_tools(session.get_bind(), project.id)[0]

    assert tool.name == "publish_to_github" and tool.needs_approval is True

    said = tool.function(name="site", private=True)

    assert said.startswith("The project is on GitHub at https://github.com/joe/site, private.") and ".env" in said


def test_nothing_is_sent_when_a_secrets_file_is_still_kept_by_git_somewhere_in_the_project(hub, project):
    signed_in(hub)
    folder = Path(project.path)
    (folder / "api").mkdir()
    (folder / "api" / ".env").write_text("KEY=deep\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=folder, check=True)
    subprocess.run(["git", "add", "-f", "api/.env", "main.py"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=folder, check=True)

    refused = TestClient(app).post(f"/projects/{project.id}/github", json={"name": "site"})

    assert refused.status_code == 422 and "Nothing was sent: api/.env would have gone with it" in refused.json()["detail"]
    assert not any(item["args"][:2] == ["repo", "create"] for item in asked(hub))


def test_what_is_changed_and_not_committed_is_not_sent_and_the_owner_is_told_how_much(hub, project):
    signed_in(hub)
    folder = Path(project.path)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=folder, check=True)
    (folder / ".gitignore").write_text(".env\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=folder, check=True)
    (folder / "main.py").write_text("print(2)\n", encoding="utf-8")
    (folder / "new.py").write_text("x = 1\n", encoding="utf-8")

    made = TestClient(app).post(f"/projects/{project.id}/github", json={"name": "site"}).json()

    assert made["not_sent"] == 2 and made["kept_out"] == []
    assert subprocess.run(["git", "log", "--oneline"], cwd=folder, capture_output=True, text=True).stdout.count("\n") == 1  # nothing was committed for them
