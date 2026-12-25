"""The place the owner's repositories live: signing in to it once for the whole app, putting a project on it, and
bringing one down from it.

The sign-in is the host's own, done in the owner's browser: this app shows a short code, the owner approves it on the
host's site, and nothing is pasted or stored here. It is done through the host's own command-line program, which keeps
the sign-in on this computer the way it does for a terminal, so the Git panel, the owner's terminals and their agents
all work as the same person with the same rights.

A host is one entry: its name, its program, and how that program is asked each thing. GitHub is the first."""
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from app.runtime import outside, terminals

LOG = logging.getLogger("uvicorn.error")

HOSTS = {
    "github": {
        "title": "GitHub", "program": "gh", "site": "github.com",
        "install": {"nt": "winget install --id GitHub.cli", "posix": "brew install gh"},
        "who": ["api", "user", "--jq", ".login"],
        "sign_in": ["auth", "login", "--web", "--hostname", "github.com", "--git-protocol", "https", "--scopes", "repo,workflow"],
        "use_for_git": ["auth", "setup-git"], "sign_out": ["auth", "logout", "--hostname", "github.com"],
        "list": ["repo", "list", "--limit", "200", "--json", "nameWithOwner,isPrivate,description,updatedAt,url"],
        "create": ["repo", "create", "{name}", "{visibility}", "--source", ".", "--remote", "origin", "--push"],
        "clone": ["repo", "clone", "{repo}", "{folder}"],
        "own_tokens": ("GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"),  # never given to it: with one of these it would act as that token and not as the owner
    },
}
CODE = re.compile(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b")
ADDRESS = re.compile(r"https://[^\s]+")
NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
CODE_SECONDS = 20  # how long the host is given to hand over a code
SECRET_FILES = (".env", ".env.local", ".env.production", ".env.development")  # never sent to a host, whatever the project's own list says

signing = {}  # host -> the sign-in under way: its process and what it printed


class Refused(ValueError):
    pass


def host(name="github"):
    if name not in HOSTS:
        raise Refused("That is not a place this app can put repositories yet.")

    return HOSTS[name]


def program(name="github"):
    return outside.where(host(name)["program"])


def environment(name="github"):
    return {**terminals.held_back(dict(os.environ), host(name)["own_tokens"]), "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GIT_TERMINAL_PROMPT": "0"}


def run(words, folder=None, seconds=120, name="github"):
    """Runs a command and gives back (whether it worked, what it printed). Never raises for a command that failed."""
    try:
        done = subprocess.run(words, cwd=folder, env=environment(name), capture_output=True, timeout=seconds, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, "It took too long and was stopped."
    except OSError as error:
        return False, str(error)

    return done.returncode == 0, (done.stdout.decode("utf-8", "replace") + done.stderr.decode("utf-8", "replace")).strip()


def asked(name, key, folder=None, seconds=120, made=None):
    found = program(name)

    if found is None:
        raise Refused(f"{host(name)['title']}'s own program is not on this computer. Install it first.")

    return run([found, *[outside.filled(word, made or {}) for word in host(name)[key]]], folder, seconds, name)


KNOWN_SECONDS = 60
known = {}  # host -> (when, who the owner was found to be signed in as): asked of the host at most once in a while


def status(name="github", fresh=False):
    """Whether the host's program is here and who the owner is signed in as, if anyone."""
    when, answer = known.get(name, (None, None))

    if fresh or when is None or time.monotonic() - when > KNOWN_SECONDS:
        answer = found_status(name)
        known[name] = (time.monotonic(), answer)

    return dict(answer)


def found_status(name):
    described = host(name)
    found = program(name)
    install = described["install"].get(os.name, "")

    if found is None:
        return {"host": name, "title": described["title"], "installed": False, "signed_in": False, "login": "", "install": install}

    ok, said = asked(name, "who", seconds=20)
    login = said.splitlines()[0].strip() if ok and said else ""

    return {"host": name, "title": described["title"], "installed": True, "signed_in": bool(login), "login": login, "install": install}


def sign_in(name="github"):
    """Begins the host's own sign-in and gives back the short code to approve on its site, and where. The sign-in
    carries on by itself once the owner has approved it."""
    found = program(name)

    if found is None:
        raise Refused(f"{host(name)['title']}'s own program is not on this computer. Install it first.")

    old = signing.pop(name, None)

    if old is not None and old["process"].poll() is None:
        old["process"].kill()

    try:
        process = subprocess.Popen([found, *host(name)["sign_in"]], env={**environment(name), "BROWSER": "echo"}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except OSError as error:
        raise Refused(f"The sign-in could not be started: {error}")

    state = {"process": process, "printed": ""}
    signing[name] = state

    def listen():
        for line in iter(process.stdout.readline, b""):
            state["printed"] += line.decode("utf-8", "replace")

        if process.wait() == 0:
            asked(name, "use_for_git", seconds=30)  # git itself then pushes and pulls as the same person

        known.pop(name, None)

    threading.Thread(target=listen, daemon=True, name=f"sign-in-{name}").start()
    until = time.monotonic() + CODE_SECONDS

    while time.monotonic() < until:
        code = CODE.search(state["printed"])

        if code:
            where = next((address for address in ADDRESS.findall(state["printed"]) if "device" in address), f"https://{host(name)['site']}/login/device")

            return {"code": code.group(1), "address": where.rstrip(".,")}

        if process.poll() is not None:
            break

        time.sleep(0.1)

    said = " ".join(state["printed"].split())[-300:]

    raise Refused(f"{host(name)['title']} did not give a code to sign in with{': ' + said if said else ''}. You can also sign in from a terminal here: gh auth login")


def sign_out(name="github"):
    asked(name, "sign_out", seconds=30)

    return status(name, fresh=True)


def repositories(name="github"):
    ok, said = asked(name, "list", seconds=60)

    if not ok:
        raise Refused(f"Your repositories could not be listed: {said[-300:]}")

    try:
        found = json.loads(said)
    except ValueError:
        raise Refused("Your repositories could not be read.")

    return [{"name": item.get("nameWithOwner", ""), "private": bool(item.get("isPrivate")), "about": item.get("description") or "", "updated": item.get("updatedAt") or "", "address": item.get("url") or ""} for item in found]


def git(folder, *words, seconds=120):
    return run(["git", *words], folder, seconds)


def where_it_is(project):
    """Where the project lives on a host, when it does: the address its code is pushed to."""
    if not (Path(project.path) / ".git").exists():
        return {"is_repository": False, "remote": "", "name": ""}

    ok, said = git(project.path, "remote", "get-url", "origin", seconds=15)
    remote = said.strip() if ok else ""
    name = remote.split("github.com")[-1].lstrip(":/").removesuffix(".git") if remote else ""

    return {"is_repository": True, "remote": remote, "name": name, "address": f"https://github.com/{name}" if "github.com" in remote and name else ""}


def keep_secrets_out(folder):
    """Makes sure the files a project keeps its keys in are never sent. Any that are there and not already left out are
    added to the project's list of what git leaves out. Returns the ones it added."""
    root = Path(folder)
    added = []

    for name in SECRET_FILES:
        if (root / name).is_file() and not git(folder, "check-ignore", "-q", name, seconds=15)[0]:
            added.append(name)

    if added:
        ignore = root / ".gitignore"
        before = ignore.read_text(encoding="utf-8", errors="replace") if ignore.is_file() else ""
        ignore.write_text(before + ("" if before.endswith("\n") or not before else "\n") + "\n".join(added) + "\n", encoding="utf-8")
        git(folder, "rm", "--cached", "--quiet", "--ignore-unmatch", *added, seconds=30)  # one that was being kept before stays on disk and stops being sent

    return added


def publish(project, repo_name, private=True, name="github"):
    """Puts a project on the host: makes the repository, points the project at it and sends the code. A project that is
    not kept by git yet is started, and one with nothing saved gets a first save. Private unless asked otherwise."""
    repo_name = (repo_name or "").strip()

    if not NAME.fullmatch(repo_name):
        raise Refused("Name the repository with letters, digits, dots, dashes and underscores only.")

    folder = project.path
    here = where_it_is(project)

    if here["remote"]:
        raise Refused(f"This project is already on {here['name'] or here['remote']}.")

    if not status(name)["signed_in"]:
        raise Refused(f"Sign in to {host(name)['title']} first.")

    if not here["is_repository"]:
        ok, said = git(folder, "init", "-b", "main")

        if not ok:
            raise Refused(f"Git could not be started in the project: {said[-300:]}")

    kept_out = keep_secrets_out(folder)

    if not git(folder, "rev-parse", "--verify", "HEAD", seconds=15)[0] or kept_out:
        git(folder, "add", "-A")
        ok, said = git(folder, "commit", "-m", "First commit" if not git(folder, "rev-parse", "--verify", "HEAD", seconds=15)[0] else "Keep secret files out of the repository")

        if not ok and "nothing to commit" not in said:
            raise Refused(f"The project's files could not be saved to git: {said[-300:]}")

    # Checked once more before anything leaves this computer: a secrets file that is still among what git keeps stops it
    kept = git(folder, "ls-files", seconds=30)[1].splitlines()
    leaking = [file for file in kept if Path(file).name in SECRET_FILES]

    if leaking:
        raise Refused(f"Nothing was sent: {', '.join(leaking)} would have gone with it, and may hold keys. Take it out of git first.")

    ok, said = asked(name, "create", folder, 300, {"name": repo_name, "visibility": "--private" if private else "--public"})

    if not ok:
        raise Refused(f"{host(name)['title']} would not make the repository: {said[-400:]}")

    # What was changed and not yet saved to git stays on this computer: only what git has saved is sent
    waiting = [line for line in git(folder, "status", "--porcelain", seconds=30)[1].splitlines() if line.strip()]

    return {**where_it_is(project), "kept_out": kept_out, "private": bool(private), "not_sent": len(waiting)}


def clone(repo, into, name="github"):
    """Brings a repository down into a new folder under `into`, named after it. Returns the folder."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", repo or ""):
        raise Refused("Name the repository as owner/name.")

    target = Path(into) / repo.split("/")[1]

    if target.exists():
        raise Refused(f"There is already a folder named {target.name} there.")

    ok, said = asked(name, "clone", str(into), 600, {"repo": repo, "folder": str(target)})

    if not ok:
        raise Refused(f"The repository could not be brought down: {said[-400:]}")

    return target


def agent_tools(engine, project_id):
    """What an agent can do with the host in a project: put the project on it. The owner is always asked first."""
    from sqlalchemy.orm import Session

    from app.persistence.models import Project
    from app.runtime.types import Tool

    def publish_to_github(name, private=True):
        with Session(engine) as own:
            project = own.get(Project, project_id)

            if project is None:
                return "Error: the project is no longer open."

            try:
                made = publish(project, name, private is not False)
            except Refused as error:
                return f"Error: {error}"

        return (
            f"The project is on GitHub at {made.get('address') or made['remote']}, {'private' if made['private'] else 'public'}."
            + (f" These files were kept out because they hold secrets: {', '.join(made['kept_out'])}." if made["kept_out"] else "")
            + (f" {made['not_sent']} changed files are not committed yet, so they were not sent." if made["not_sent"] else "")
        )

    return [Tool(
        name="publish_to_github",
        description="Put this project on GitHub as a new repository under the user's own account, signed in as them: makes the repository, points the project at it and pushes the code. Private unless the user asked for public. The user is asked to approve it first.",
        parameters={"type": "object", "properties": {"name": {"type": "string", "description": "The repository's name."}, "private": {"type": "boolean", "description": "True unless the user asked for a public repository."}}, "required": ["name", "private"]},
        function=publish_to_github, permission="run_command", needs_approval=True, timeout=400,
    )]
