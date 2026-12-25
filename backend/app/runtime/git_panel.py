"""Git for a project, as the Code window's Git panel and the agents use it: what has changed, saving it, sending and
fetching, branches, history, conflicts and pull requests. And searching the project's files.

Everything is done by git itself, and by the host's own program for pull requests, run in the project's folder as the
owner. Nothing here keeps a copy of what git knows: each question is asked of git when it is wanted."""
import fnmatch
import json
import re
from pathlib import Path

from app.runtime import git_host, locks
from app.runtime.git_host import Refused, git
from app.runtime.projects import NOT_SEARCHED

SAID = {"M": "changed", "A": "added", "D": "deleted", "R": "renamed", "C": "copied", "T": "changed", "?": "new", "U": "conflict"}
MOST_SHOWN = 400_000  # a bigger file is not shown side by side
MOST_HISTORY = 100
MOST_FOUND = 2000
MOST_FILE = 1_500_000  # a bigger file is not searched
BRANCH = re.compile(r"^(?!-)(?!.*\.\.)(?!.*[ ~^:?*\[\\])[A-Za-z0-9._/-]{1,120}$")


def repo(project):
    if not (Path(project.path) / ".git").exists():
        raise Refused("This project is not kept by git yet. Publish it to GitHub, or start git in it, from the Git panel.")

    return project.path


def must(folder, *words, seconds=120):
    ok, said = git(folder, *words, seconds=seconds)

    if not ok:
        raise Refused(said.strip()[-600:] or "Git could not do that.")

    return said


def checked(project, paths):
    """Paths given by the page, each made sure to be inside the project."""
    root = Path(project.path).resolve()

    for path in paths:
        if not (root / path).resolve().is_relative_to(root):
            raise Refused("That file is not in the project.")

    return list(paths)


def state(project):
    """Where the project stands: its branch, how far it is ahead of and behind where it is sent, and each changed file,
    once for what is ready to be committed and once for what is not."""
    if not (Path(project.path) / ".git").exists():
        return {"is_repository": False}

    folder = project.path
    said = must(folder, "status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all", seconds=60)
    branch, upstream, ahead, behind = "", "", 0, 0
    staged, changed, conflicts = [], [], []
    parts = said.split("\0")
    at = 0

    while at < len(parts):
        line = parts[at]
        at += 1

        if line.startswith("# branch.head "):
            branch = line[14:]
        elif line.startswith("# branch.upstream "):
            upstream = line[18:]
        elif line.startswith("# branch.ab "):
            ahead, behind = (abs(int(number)) for number in line[12:].split())
        elif line.startswith("1 ") or line.startswith("2 "):
            fields = line.split(" ", 9 if line[0] == "2" else 8)
            marks, path = fields[1], fields[-1]

            if line[0] == "2":
                at += 1  # the name it had before, which follows a renamed file

            if marks[0] != ".":
                staged.append({"path": path, "state": SAID.get(marks[0], "changed")})

            if marks[1] != ".":
                changed.append({"path": path, "state": SAID.get(marks[1], "changed")})
        elif line.startswith("u "):
            conflicts.append({"path": line.split(" ", 10)[-1], "state": "conflict"})
        elif line.startswith("? "):
            changed.append({"path": line[2:], "state": "new"})

    remote = git(folder, "remote", "get-url", "origin", seconds=15)
    default = default_branch(folder)

    return {
        "is_repository": True, "branch": branch, "upstream": upstream, "ahead": ahead, "behind": behind, "has_remote": remote[0], "default_branch": default,
        "staged": staged, "changed": changed, "conflicts": conflicts, "merging": (Path(folder) / ".git" / "MERGE_HEAD").exists() or (Path(folder) / ".git" / "rebase-merge").exists(),
    }


def default_branch(folder):
    """The branch everything is merged into: what the place it is sent to calls its main one, else main or master."""
    ok, said = git(folder, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", seconds=15)

    if ok and said.strip():
        return said.strip().split("/", 1)[-1]

    names = git(folder, "branch", "--format=%(refname:short)", seconds=15)[1].split()

    return next((name for name in ("main", "master") if name in names), names[0] if names else "main")


def shown(folder, name):
    """A file as git holds it, exactly: every line ending and the last one too."""
    import subprocess

    try:
        done = subprocess.run(["git", "show", name], cwd=folder, env=git_host.environment(), capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""

    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


def diff(project, path, staged=False):
    """A changed file as it was and as it is, to show side by side: for what is ready to commit, the last commit against
    what is ready, and otherwise what is ready against the file on disk."""
    folder = repo(project)
    checked(project, [path])
    before = shown(folder, f"HEAD:{path}") if staged else (shown(folder, f":{path}") if git(folder, "ls-files", "--error-unmatch", path, seconds=15)[0] else "")

    if staged:
        after = shown(folder, f":{path}")
    else:
        target = Path(folder) / path

        try:
            after = target.read_bytes().decode("utf-8") if target.is_file() else ""
        except UnicodeDecodeError:
            return {"path": path, "cannot_show": "This is not a text file."}

    if len(before) > MOST_SHOWN or len(after) > MOST_SHOWN:
        return {"path": path, "cannot_show": "This file is too big to show side by side."}

    return {"path": path, "before": before.replace("\r\n", "\n"), "after": after.replace("\r\n", "\n")}


def stage(project, paths):
    must(repo(project), "add", "-A", "--", *checked(project, paths))

    return state(project)


def unstage(project, paths):
    folder = repo(project)
    checked(project, paths)

    if git(folder, "rev-parse", "--verify", "HEAD", seconds=15)[0]:
        must(folder, "restore", "--staged", "--", *paths)
    else:
        must(folder, "rm", "--cached", "--quiet", "--", *paths)

    return state(project)


def discard(project, paths):
    """Throws away what was changed in files since they were last staged or committed. A new file is deleted. This
    cannot be undone by git, so the page asks first, and a file the owner has locked is never touched."""
    folder = repo(project)

    for path in checked(project, paths):
        try:
            locks.check(folder, str(Path(folder) / path))
        except locks.Locked as error:
            raise Refused(str(error))

    for path in paths:
        if git(folder, "ls-files", "--error-unmatch", path, seconds=15)[0]:
            must(folder, "restore", "--worktree", "--", path)
        else:
            (Path(folder) / path).unlink(missing_ok=True)

    return state(project)


def commit(project, message):
    """Saves what is ready as a commit. With nothing made ready, everything that has changed is taken, the way a first
    commit of a morning's work is usually meant."""
    folder = repo(project)
    message = (message or "").strip()

    if not message:
        raise Refused("Say what the commit is, in a few words.")

    now = state(project)

    if now["conflicts"]:
        raise Refused("Settle the conflicts first.")

    if not now["staged"]:
        if not now["changed"]:
            raise Refused("There is nothing to commit.")

        git_host.keep_secrets_out(folder)
        must(folder, "add", "-A")

    said = git(folder, "commit", "-m", message)

    if not said[0]:
        raise Refused("Git does not know who you are yet. Run these once in a terminal: git config --global user.name \"Your Name\" and git config --global user.email you@example.com" if "tell me who you are" in said[1].lower() or "user.email" in said[1] else said[1].strip()[-600:])

    return state(project)


def push(project):
    folder = repo(project)
    now = state(project)

    if not now["has_remote"]:
        raise Refused("This project is not on GitHub yet. Publish it first.")

    must(folder, "push", *(() if now["upstream"] else ("--set-upstream", "origin", now["branch"])), seconds=300)

    return state(project)


def pull(project):
    folder = repo(project)
    ok, said = git(folder, "pull", "--no-rebase", "--no-edit", seconds=300)

    if not ok and not state(project)["conflicts"]:
        raise Refused(said.strip()[-600:])

    return state(project)  # with conflicts, the panel shows them to be settled


def sync(project):
    """Fetches what others sent, then sends what is here."""
    after = pull(project)

    return after if after["conflicts"] else push(project)


def branches(project):
    folder = repo(project)
    said = must(folder, "branch", "--all", "--format=%(refname:short)\t%(HEAD)\t%(committerdate:relative)\t%(subject)", seconds=30)
    listed = []

    for line in said.splitlines():
        name, here, when, subject = (line.split("\t") + ["", "", ""])[:4]

        if name and not name.endswith("/HEAD") and name != "origin":
            listed.append({"name": name, "current": here == "*", "remote": name.startswith("origin/"), "when": when, "subject": subject})

    local = {item["name"] for item in listed if not item["remote"]}

    return [item for item in listed if not item["remote"] or item["name"].split("/", 1)[1] not in local]  # one sent somewhere and also here is listed once


def switch(project, name, new=False):
    """Moves to a branch, making it first when it is new. One that is only on the remote is brought down by its name."""
    folder = repo(project)
    name = (name or "").strip()

    if not BRANCH.fullmatch(name.removeprefix("origin/")):
        raise Refused("Name the branch with letters, digits, dots, dashes, underscores and slashes only.")

    must(folder, "switch", *(["-c", name] if new else [name.removeprefix("origin/")]))

    return state(project)


def merge(project, name):
    folder = repo(project)

    if not BRANCH.fullmatch((name or "").removeprefix("origin/")):
        raise Refused("That is not a branch.")

    ok, said = git(folder, "merge", "--no-edit", name)

    if not ok and not state(project)["conflicts"]:
        raise Refused(said.strip()[-600:])

    return state(project)


def history(project, path=None):
    folder = repo(project)

    if not git(folder, "rev-parse", "--verify", "HEAD", seconds=15)[0]:
        return []

    said = must(folder, "log", f"-n{MOST_HISTORY}", "--format=%H%x1f%h%x1f%an%x1f%ar%x1f%s%x1f%D", *(["--", *checked(project, [path])] if path else []), seconds=60)

    return [dict(zip(("id", "short", "who", "when", "subject", "refs"), line.split("\x1f"))) for line in said.splitlines() if line]


def commit_files(project, commit_id):
    """The files a commit changed."""
    folder = repo(project)

    if not re.fullmatch(r"[0-9a-f]{7,40}", commit_id or ""):
        raise Refused("That is not a commit.")

    said = must(folder, "show", "--name-status", "--format=", commit_id, seconds=30)

    return [{"path": line.split("\t")[-1], "state": SAID.get(line[0], "changed")} for line in said.splitlines() if "\t" in line]


# ---- conflicts ----

def settle(project, path, take):
    """Settles a conflicted file by taking one side whole, or as it now stands on disk once it has been put right by
    hand or by an agent."""
    folder = repo(project)
    checked(project, [path])

    if take in ("mine", "theirs"):
        must(folder, "checkout", "--ours" if take == "mine" else "--theirs", "--", path)
    elif take != "as it is":
        raise Refused("Take mine, theirs, or the file as it is.")
    elif re.search(r"^(<{7}|={7}|>{7})( |$)", (Path(folder) / path).read_text(encoding="utf-8", errors="replace"), re.M):
        raise Refused("The file still has conflict markers in it. Put them right first.")

    must(folder, "add", "--", path)

    return state(project)


def finish_merge(project):
    folder = repo(project)

    if state(project)["conflicts"]:
        raise Refused("There are still conflicts to settle.")

    ok, said = git(folder, "commit", "--no-edit")

    if not ok and "nothing to commit" not in said:
        raise Refused(said.strip()[-600:])

    return state(project)


def abandon_merge(project):
    must(repo(project), "merge", "--abort")

    return state(project)


# ---- pull requests, through the host's own program ----

def host_asked(project, words, seconds=120):
    found = git_host.program()

    if found is None:
        raise Refused("GitHub's own program is not on this computer. Install it from the Git panel first.")

    ok, said = git_host.run([found, *words], repo(project), seconds)

    if not ok:
        raise Refused(said.strip()[-600:] or "GitHub would not do that.")

    return said


def checks_of(rollup):
    states = [str(item.get("conclusion") or item.get("state") or item.get("status") or "").upper() for item in rollup or []]

    if not states:
        return "none"

    if any(state in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED") for state in states):
        return "failing"

    return "passing" if all(state in ("SUCCESS", "NEUTRAL", "SKIPPED") for state in states) else "running"


def pull_requests(project):
    said = host_asked(project, ["pr", "list", "--state", "open", "--limit", "50", "--json", "number,title,headRefName,baseRefName,url,isDraft,statusCheckRollup,author,reviewDecision"])

    return [
        {"number": item["number"], "title": item["title"], "from": item["headRefName"], "into": item["baseRefName"], "address": item["url"], "draft": bool(item.get("isDraft")),
         "checks": checks_of(item.get("statusCheckRollup")), "by": (item.get("author") or {}).get("login", ""), "review": (item.get("reviewDecision") or "").lower().replace("_", " ")}
        for item in json.loads(said or "[]")
    ]


def open_pull_request(project, title, body=""):
    """Sends the branch if it has not been sent, and opens a pull request from it into the main branch."""
    now = state(project)

    if now["branch"] == now["default_branch"]:
        raise Refused(f"You are on {now['branch']}, which is the branch pull requests go into. Make a branch for the work first.")

    if not (title or "").strip():
        raise Refused("Give the pull request a title.")

    push(project)
    said = host_asked(project, ["pr", "create", "--title", title.strip(), "--body", body or "", "--base", now["default_branch"], "--head", now["branch"]])

    return {"address": next((word for word in said.split() if word.startswith("https://")), "")}


def merge_pull_request(project, number):
    host_asked(project, ["pr", "merge", str(int(number)), "--merge"])

    return pull_requests(project)


# ---- searching the project ----

def searched_files(root):
    for folder, names, files in __import__("os").walk(root):
        names[:] = [name for name in names if name not in NOT_SEARCHED and not name.startswith(".git")]

        for file in files:
            yield Path(folder) / file


def pattern_for(query, regex=False, case=False, word=False):
    if not query:
        raise Refused("Type something to search for.")

    try:
        text = query if regex else re.escape(query)

        return re.compile(rf"\b(?:{text})\b" if word else text, 0 if case else re.IGNORECASE)
    except re.error as error:
        raise Refused(f"That pattern cannot be used: {error}")


def search(project, query, regex=False, case=False, word=False, only=""):
    """Every line in the project's files that has the text, file by file. Folders of other people's files and built ones
    are left out, and so is anything that is not text."""
    root = Path(project.path).resolve()
    wanted = pattern_for(query, regex, case, word)
    globs = [part.strip() for part in (only or "").split(",") if part.strip()]
    found, count = [], 0

    for file in searched_files(root):
        path = file.relative_to(root).as_posix()

        if globs and not any(fnmatch.fnmatch(path, glob) or fnmatch.fnmatch(file.name, glob) for glob in globs):
            continue

        try:
            if file.stat().st_size > MOST_FILE:
                continue

            text = file.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        lines = []

        for number, line in enumerate(text.split("\n"), 1):
            hits = [(match.start(), match.end()) for match in wanted.finditer(line) if match.end() > match.start()]

            if hits:
                lines.append({"line": number, "text": line.rstrip("\r")[:400], "hits": hits[:20]})
                count += len(hits)

        if lines:
            found.append({"path": path, "lines": lines})

        if count >= MOST_FOUND:
            return {"files": found, "count": count, "cut": True}

    return {"files": found, "count": count, "cut": False}


def replace(project, query, new, regex=False, case=False, word=False, only="", paths=None):
    """Replaces the text in every file it was found in, or only in the files named. Every file is checked first, so a
    locked one stops all of it before anything is changed."""
    root = Path(project.path).resolve()
    wanted = pattern_for(query, regex, case, word)
    files = [item["path"] for item in search(project, query, regex, case, word, only)["files"] if paths is None or item["path"] in paths]

    for path in files:
        try:
            locks.check(str(root), str(root / path))
        except locks.Locked as error:
            raise Refused(str(error))

    changed, count = [], 0

    for path in files:
        before = (root / path).read_bytes().decode("utf-8")
        after, made = wanted.subn(new if regex else new.replace("\\", "\\\\"), before)

        if made:
            (root / path).write_bytes(after.encode("utf-8"))
            changed.append(path)
            count += made

    return {"changed": changed, "count": count}


# ---- the same, for agents ----

def agent_tools(engine, project_id):
    """What an agent can do with git in a project. It works on a branch of its own: it cannot commit to, or send, the
    branch everything is merged into. Landing work there is the owner's to do, from a pull request."""
    from sqlalchemy.orm import Session

    from app.persistence.models import Project
    from app.runtime.types import Tool

    def project():
        with Session(engine) as own:
            found = own.get(Project, project_id)

            if found is None:
                raise Refused("The project is no longer open.")

            own.expunge(found)

            return found

    def guarded(work):
        def run(**given):
            try:
                return work(project(), **given)
            except Refused as error:
                return f"Error: {error}"

        return run

    def told(now):
        lines = [f"On branch {now['branch']}" + (f", {now['ahead']} ahead of and {now['behind']} behind where it is sent" if now["upstream"] else ", not sent anywhere yet") + f". The main branch is {now['default_branch']}."]
        lines += [f"Conflict: {item['path']}" for item in now["conflicts"]]
        lines += [f"Ready to commit, {item['state']}: {item['path']}" for item in now["staged"]]
        lines += [f"Not ready, {item['state']}: {item['path']}" for item in now["changed"]]

        return "\n".join(lines) if len(lines) > 1 else lines[0] + " Nothing has changed."

    def not_on_main(now):
        if now["branch"] == now["default_branch"]:
            raise Refused(f"You are on {now['branch']}, the branch everything is merged into, and may not commit to it or send it. Call git_branch to make a branch for this work first.")

    def git_status(mine):
        now = state(mine)

        return told(now) if now["is_repository"] else "This project is not kept by git yet."

    def git_branch(mine, name):
        names = [item["name"] for item in branches(mine)]

        return told(switch(mine, name, new=name not in names and f"origin/{name}" not in names))

    def git_commit(mine, message):
        not_on_main(state(mine))

        return told(commit(mine, message))

    def git_push(mine):
        not_on_main(state(mine))

        return told(push(mine))

    def pull_request(mine, title, body):
        made = open_pull_request(mine, title, body)

        return f"The pull request is open at {made['address']}. The user merges it." if made["address"] else "The pull request is open. The user merges it."

    text = {"type": "string"}
    none = {"type": "object", "properties": {}}

    return [
        Tool(name="git_status", description="Where the project stands in git: the branch, what has changed, what is ready to commit and any conflicts.", parameters=none, function=guarded(git_status), permission="read_file", timeout=90),
        Tool(name="git_branch", description="Move to a branch, making it when it does not exist. Do this before you commit: your work goes on a branch of its own, never on the main branch.", parameters={"type": "object", "properties": {"name": {**text, "description": "The branch's name, short and about the work, such as fix/login-redirect."}}, "required": ["name"]}, function=guarded(git_branch), permission="run_command", timeout=90),
        Tool(name="git_commit", description="Commit what has changed on the branch you are on, with a message that says what was done and why. Refused on the main branch.", parameters={"type": "object", "properties": {"message": {**text, "description": "What the commit does, in the words of a good commit message."}}, "required": ["message"]}, function=guarded(git_commit), permission="run_command", timeout=120),
        Tool(name="git_push", description="Send the branch you are on to GitHub, as the user. Refused on the main branch.", parameters=none, function=guarded(git_push), permission="run_command", timeout=400),
        Tool(name="open_pull_request", description="Open a pull request from the branch you are on into the main branch, sending the branch first if needed. The user reviews and merges it: you never merge.", parameters={"type": "object", "properties": {"title": text, "body": {**text, "description": "What changed and why, and how it was checked."}}, "required": ["title", "body"]}, function=guarded(pull_request), permission="run_command", timeout=400),
    ]
