import asyncio
import os
import re
from pathlib import Path

from app.runtime import locks, vault
from app.runtime.types import Tool
from app.tools import dev_server, file_tools, github_publish, github_tools, repo_download, sandbox_tools
from app.tools.file_tools import write_file_from
from app.tools.github_edit import apply_edits, edit_list, file_text

READ_CHARS = 20_000
MAX_READ_BYTES = 5_000_000
MAX_LISTED = 300
MAX_MATCHES = 100
MAX_SEARCHED_BYTES = 2_000_000
LINE_CHARS = 200
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", ".cache", ".pytest_cache"}
REPLACED = {"read_file", "write_file", "run_command"}


def agent_workspace(agent_id):
    """Every agent gets its own folder, so one agent's files never mix with another's."""
    return file_tools.WORKSPACE / "agents" / str(agent_id)


def inside(base, path):
    base = Path(base).resolve()
    target = (base / (path or "")).resolve()

    if target != base and not target.is_relative_to(base):
        raise PermissionError("Access denied: paths must stay inside your workspace.")

    return target


def read_text(target, path):
    if not target.is_file():
        raise FileNotFoundError(f"{path} is not a file in your workspace.")

    if target.stat().st_size > MAX_READ_BYTES:
        raise ValueError(f"{path} is too large to read ({target.stat().st_size} bytes). Search it or read a line range with the shell.")

    try:
        return target.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{path} is not a text file.")


def read_lines(workspace, path, start_line=0, end_line=0):
    return file_text(read_text(inside(workspace, path), path), start_line, end_line, READ_CHARS)


def edit_file(workspace, path, edits):
    target = inside(workspace, path)
    locks.check(workspace, target)
    text = read_text(target, path)
    changes = edit_list(path, edits)

    if "\r\n" in text:
        changes = [{k: v.replace("\r\n", "\n").replace("\n", "\r\n") for k, v in change.items()} for change in changes]

    target.write_bytes(apply_edits(path, text, changes).encode("utf-8"))

    return f"Edited {path}: {len(changes)} change{'s' if len(changes) != 1 else ''} applied."


def list_files(workspace, path="", depth=2):
    root = inside(workspace, path)

    if not root.is_dir():
        raise FileNotFoundError(f"{path or 'The workspace'} is not a folder.")

    depth = min(max(int(depth or 2), 1), 8)
    lines = []

    def walk(folder, level):
        for item in sorted(folder.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            if len(lines) >= MAX_LISTED:
                return

            shown = item.relative_to(root).as_posix()

            if item.is_dir():
                if item.name in SKIP_DIRS:
                    lines.append(f"dir  {shown}/ (not listed)")
                    continue

                lines.append(f"dir  {shown}/")

                if level < depth:
                    walk(item, level + 1)
            else:
                lines.append(f"file {shown} ({item.stat().st_size} bytes)")

    walk(root, 1)

    if len(lines) >= MAX_LISTED:
        lines.append(f"[Stopped at {MAX_LISTED} entries. List a deeper folder to see more.]")

    return "\n".join(lines) or "(empty)"


def searchable(root):
    files = []

    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        files += [Path(folder, name) for name in sorted(names)]

    return files


def search_files(workspace, pattern, path=""):
    root = inside(workspace, path)

    try:
        wanted = re.compile(pattern)
    except re.error:
        wanted = re.compile(re.escape(pattern))

    found = []
    files = [root] if root.is_file() else searchable(root)

    for file in files:
        if len(found) >= MAX_MATCHES:
            break

        try:
            if file.stat().st_size > MAX_SEARCHED_BYTES or not file.resolve().is_relative_to(Path(workspace).resolve()):
                continue

            data = file.read_bytes()
        except OSError:
            continue

        if b"\0" in data[:1024]:
            continue

        shown = file.relative_to(Path(workspace).resolve()).as_posix()

        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            if wanted.search(line):
                found.append(f"{shown}:{number}: {line.strip()[:LINE_CHARS]}")

                if len(found) >= MAX_MATCHES:
                    break

    if not found:
        return "No matches."

    more = f"\n[Stopped at {MAX_MATCHES} matches. Narrow the search.]" if len(found) >= MAX_MATCHES else ""

    return "\n".join(found) + more


def collect_files(base, paths):
    """The files named, with any folder in the list replaced by what is inside it. Paths are relative to base."""
    base = Path(base).resolve()
    found = {}

    for path in paths:
        target = inside(base, path)

        if target.is_dir():
            candidates = []

            for folder, dirs, names in os.walk(target):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                candidates += [Path(folder, name) for name in names]
        elif target.is_file():
            candidates = [target]
        else:
            raise FileNotFoundError(f"{path} is not a file or folder in your workspace.")

        for file in candidates:
            if not file.resolve().is_relative_to(base):
                continue

            if len(found) >= github_publish.MAX_FILES:
                raise ValueError(f"That is more than {github_publish.MAX_FILES} files. Send them in groups.")

            found[file.relative_to(base).as_posix()] = file.read_bytes()

    return found


async def publish(workspace, repo, title, body, branch, folder, paths, deleted, add_to_existing):
    """Opens a pull request from files in the workspace. The contents are read here, so they never pass through the model."""
    files = collect_files(inside(workspace, folder), paths)

    return await github_publish.publish_changes(repo, title, body, branch, files, deleted, add_to_existing)


async def download(workspace, repo, ref, folder):
    name = (folder or "").strip() or repo.rsplit("/", 1)[-1]
    destination = inside(workspace, name)
    locks.check(workspace, destination)  # a download replaces the folder it lands in, so never one that is locked or holds a lock

    return await repo_download.download_repo(destination, repo, ref)


def read_file_tool(workspace):
    return Tool(
        name="read_file",
        description="Read a text file in your workspace. Long files come back in parts: use start_line and end_line to read a range, or 0 for both to start at the top.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to your workspace."},
                "start_line": {"type": "integer", "description": "First line to read, or 0 for the top."},
                "end_line": {"type": "integer", "description": "Last line to read, or 0 for as much as fits."},
            },
            "required": ["path", "start_line", "end_line"],
            "additionalProperties": False,
        },
        function=lambda path, start_line, end_line: read_lines(workspace, path, start_line, end_line),
    )


def write_file_tool(workspace, ask):
    return Tool(
        name="write_file",
        description="Create a text file in your workspace, or replace one. For a small change to an existing file, use edit_file instead.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to your workspace."},
                "content": {"type": "string", "description": "The full text of the file."},
                "overwrite": {"type": "boolean", "description": "True to replace the file if it exists."},
            },
            "required": ["path", "content", "overwrite"],
            "additionalProperties": False,
        },
        function=lambda path, content, overwrite: write_file_from(workspace, path, content, overwrite),
        needs_approval=ask,
    )


def edit_file_tool(workspace, ask):
    return Tool(
        name="edit_file",
        description="Change an existing file in your workspace with find-and-replace edits, applied in order. Each find must be exact text that appears once in the file, so include enough surrounding lines.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to your workspace."},
                "edits": {
                    "type": "array",
                    "description": "The changes to make.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "find": {"type": "string", "description": "Exact text that appears once."},
                            "replace": {"type": "string", "description": "What to put in its place."},
                        },
                        "required": ["find", "replace"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["path", "edits"],
            "additionalProperties": False,
        },
        function=lambda path, edits: edit_file(workspace, path, edits),
        needs_approval=ask,
        permission="write_file",
    )


def list_files_tool(workspace):
    return Tool(
        name="list_files",
        description="List the files and folders in your workspace. Folders like node_modules and .git are shown but not opened.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "A folder relative to your workspace, or an empty string for the top."},
                "depth": {"type": "integer", "description": "How many levels to show, from 1 to 8. Use 2 if unsure."},
            },
            "required": ["path", "depth"],
            "additionalProperties": False,
        },
        function=lambda path, depth: list_files(workspace, path, depth),
        permission="read_file",
    )


def search_files_tool(workspace):
    return Tool(
        name="search_files",
        description="Search the text files in your workspace for a pattern (a regular expression, or plain text) and list the matching lines with their file and line number.",
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "What to look for."},
                "path": {"type": "string", "description": "A file or folder to search, or an empty string for everything."},
            },
            "required": ["pattern", "path"],
            "additionalProperties": False,
        },
        function=lambda pattern, path: search_files(workspace, pattern, path),
        permission="read_file",
    )


UNLISTED = {"node_modules", ".git", "__pycache__", ".venv", "venv", ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache"}  # folders of other people's files, never named as the agent's work
MOST_LISTED = 20_000
MOST_NAMED = 8


def listing(workspace):
    """Every file in the workspace with its size and when it last changed, to tell what a command made. None when there
    are too many to look through quickly, and then nothing is named."""
    found = {}
    root = Path(workspace)

    try:
        for folder, folders, files in os.walk(root):
            folders[:] = [name for name in folders if name not in UNLISTED]

            for name in files:
                path = Path(folder) / name

                try:
                    seen = path.lstat()
                except OSError:
                    continue

                found[path.relative_to(root).as_posix()] = (seen.st_mtime_ns, seen.st_size)

                if len(found) > MOST_LISTED:
                    return None
    except OSError:
        return None

    return found


def named(paths):
    paths = sorted(paths)

    return ", ".join(paths[:MOST_NAMED]) + (f" and {len(paths) - MOST_NAMED} more" if len(paths) > MOST_NAMED else "")


def files_touched(before, after):
    """What a command left behind, in lines the agent and the user can both read: the files it made and the ones it changed."""
    if before is None or after is None:
        return ""

    made = [path for path in after if path not in before]
    changed = [path for path in after if path in before and after[path] != before[path]]
    gone = [path for path in before if path not in after]

    return "".join(f"\n{title}: {named(paths)}" for title, paths in (("Files made", made), ("Files changed", changed), ("Files removed", gone)) if paths)


def run_command_tool(workspace, ask):
    async def run(command, network, timeout_seconds):
        before = await asyncio.to_thread(listing, workspace)
        result = await sandbox_tools.run_command(command, network, workspace=workspace, timeout=timeout_seconds or None, dev=True)

        return f"{result}{files_touched(before, await asyncio.to_thread(listing, workspace))}"

    return Tool(
        name="run_command",
        description=(
            "Run a shell command in a Linux sandbox with Python, Node and git. Your workspace is the working directory and it persists between commands, "
            "so you can clone a repo, install packages, build and run tests there. Nothing outside the workspace is touched. "
            "There is no internet unless network is true (needed for git clone, npm install, pip install). "
            "This project has its own Python environment, already active and kept between commands and between jobs: pip install just works and stays installed, and so does npm install -g. "
            "Do not make a virtual environment in the workspace: it is slow there and leaves files in the project. A project's own node_modules go in the workspace as usual. "
            "Downloaded packages are cached, so reinstalling is quick. The shell is sh, not bash. Big installs and test runs need a larger timeout_seconds. "
            "Each command starts fresh apart from that environment and your workspace: /tmp is empty again each time and nothing keeps running in the background, so keep scripts in your workspace and use start_server for a server. "
            "With network true a command also reaches the servers you started, by their names (a database called db is the host db). "
            f"A command can be at most {sandbox_tools.MAX_COMMAND_CHARS} characters. Create and change files with write_file and edit_file, not by pasting their contents into a command: it is shorter, it cannot hit that limit, and the user sees which file changed. "
            f"The command stops after timeout_seconds (0 for {sandbox_tools.DEV_DEFAULT_SECONDS}, at most {sandbox_tools.dev_max_seconds()})."
            + vault.told() + sandbox_tools.git_told()
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command, for example: npm test"},
                "network": {"type": "boolean", "description": "True only if the command needs the internet."},
                "timeout_seconds": {"type": "integer", "description": "How long it may run, or 0 for the default."},
            },
            "required": ["command", "network", "timeout_seconds"],
            "additionalProperties": False,
        },
        function=run,
        timeout=sandbox_tools.PULL_TIMEOUT_SECONDS + sandbox_tools.dev_max_seconds() + 60,
        needs_approval=lambda arguments: ask or bool(arguments.get("network")),
    )


def use_python_tool(workspace):
    async def run(version):
        return await sandbox_tools.use_python(version, workspace)

    return Tool(
        name="use_python",
        description=(
            "Set the Python version this project's environment runs, when the project needs a different one from what `python --version` shows: "
            "check what it asks for first (.python-version, requires-python in pyproject.toml, the version its CI uses, or a package that will not install). "
            "The environment is rebuilt on that version and kept for later commands and jobs. It starts empty, so install the project's packages again afterwards. "
            "Never change a project's dependencies to suit the sandbox, and never tell the user the environment is the wrong version: fix the environment with this."
        ),
        parameters={
            "type": "object",
            "properties": {"version": {"type": "string", "description": "The version, such as 3.12 or 3.12.4."}},
            "required": ["version"],
            "additionalProperties": False,
        },
        function=run,
        permission="run_command",
        timeout=sandbox_tools.PYTHON_SECONDS + 30,
        needs_approval=lambda arguments: True,
    )


def server_command_tool(workspace):
    async def run(command, timeout_seconds):
        return await sandbox_tools.server_command(command, workspace, timeout_seconds)

    return Tool(
        name="server_command",
        description=(
            "Run a command on the user's own live server, over SSH, and get back what it printed. Use it to deploy, run database migrations, read logs, "
            "check that the site is up, and put things right when a deploy goes wrong. It is a real server with real users and data: look before you change "
            "anything, take a backup or a snapshot before a migration or a deploy, make one change at a time, check the site still answers after each, and keep "
            "a way back. Several lines run as one script, and a failed line does not stop the rest unless you start with: set -e. "
            "The user is asked before a command runs."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command or short script to run on the server."},
                "timeout_seconds": {"type": "integer", "description": f"How long it may take, up to {sandbox_tools.SERVER_SECONDS}. 0 for two minutes."},
            },
            "required": ["command", "timeout_seconds"],
            "additionalProperties": False,
        },
        function=run,
        permission="run_command",
        timeout=sandbox_tools.SERVER_SECONDS + 60,
        needs_approval=True,
    )


def docker_look_tool():
    async def run(what):
        return await sandbox_tools.docker_look(what)

    return Tool(
        name="docker_look",
        description=(
            "See what Docker on the user's own machine holds: its containers with their state, ports and size, its images, its volumes, how much disk it uses, or its version. "
            "Your sandbox has no Docker inside it, so `docker` in run_command does not work: use this, and never ask the user for a screenshot of Docker Desktop. "
            "It only lists. It cannot start, stop or remove anything."
        ),
        parameters={
            "type": "object",
            "properties": {"what": {"type": "string", "enum": list(sandbox_tools.DOCKER_LOOKS), "description": "What to list."}},
            "required": ["what"],
            "additionalProperties": False,
        },
        function=run,
        permission="run_command",
    )


def pull_request_tool(workspace):
    async def run(repo, title, body, branch, folder, paths, deleted, add_to_existing):
        return await publish(workspace, repo, title, body, branch, folder, paths, deleted, add_to_existing)

    return Tool(
        name="pull_request_from_workspace",
        description=(
            "Open a GitHub pull request from files in your workspace, once you have built and tested them. "
            "Give the changed or new files (or whole folders) in paths, and any files to remove in deleted; for a rename, list the new path in paths and the old one in deleted. "
            "Images and other binary files work. It reads the files itself, so do not paste their contents. It makes one commit on a new branch and never merges. "
            "To push more changes to a pull request you already opened, set add_to_existing and pass the same branch name. The user is asked to approve."
        ),
        parameters={
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "The repository as owner/name."},
                "title": {"type": "string", "description": "A short pull request title."},
                "body": {"type": "string", "description": "What the change does and why."},
                "branch": {"type": "string", "description": "A short branch name. It is prefixed with agent/. To add to an earlier branch, use the full name you were given."},
                "folder": {"type": "string", "description": "The folder in your workspace that holds the repo files, or an empty string if it is the workspace itself."},
                "paths": {"type": "array", "items": {"type": "string"}, "description": "Changed or new files, or folders, relative to that folder."},
                "deleted": {"type": "array", "items": {"type": "string"}, "description": "Files to delete from the repo, relative to the repo root. Use an empty list for none."},
                "add_to_existing": {"type": "boolean", "description": "True to add a commit to a branch you opened earlier, false to start a new branch."},
            },
            "required": ["repo", "title", "body", "branch", "folder", "paths", "deleted", "add_to_existing"],
            "additionalProperties": False,
        },
        function=run,
        timeout=github_tools.TIMEOUT_SECONDS * 30,
        needs_approval=True,
        permission="open_pull_request",
    )


def download_repo_tool(workspace, ask):
    async def run(repo, ref, folder):
        return await download(workspace, repo, ref, folder)

    return Tool(
        name="download_repo",
        description=(
            "Download a GitHub repository's files into your workspace, including private repositories the owner has allowed. "
            "It brings the files only, with no git history. Use this instead of git clone, which has no access to private repos."
        ),
        parameters={
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "The repository as owner/name."},
                "ref": {"type": "string", "description": "A branch, tag or commit, or an empty string for the default branch."},
                "folder": {"type": "string", "description": "A new folder in your workspace to put it in, or an empty string to use the repo name."},
            },
            "required": ["repo", "ref", "folder"],
            "additionalProperties": False,
        },
        function=run,
        timeout=github_tools.TIMEOUT_SECONDS * 30,
        needs_approval=ask,
        permission="github_read",
    )


def with_workspace(tools, workspace, trusted):
    """Swaps the single shared folder for this agent's own workspace and adds the tools for working in it.
    A trusted agent changes files and runs offline commands without asking. Network commands and pull requests always ask."""
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    ask = not trusted
    present = {tool.name for tool in tools}
    own = [
        read_file_tool(workspace), write_file_tool(workspace, ask), edit_file_tool(workspace, ask),
        list_files_tool(workspace), search_files_tool(workspace), run_command_tool(workspace, ask), use_python_tool(workspace), docker_look_tool(),
        pull_request_tool(workspace), download_repo_tool(workspace, ask), dev_server.start_server_tool(workspace), dev_server.server_logs_tool(workspace), dev_server.stop_server_tool(workspace), dev_server.screenshot_app_tool(workspace), dev_server.use_app_tool(workspace),
    ]

    if sandbox_tools.has_server():  # only once the user has said which server is theirs and given a key for it
        own.append(server_command_tool(workspace))

    return [tool for tool in tools if tool.name not in REPLACED] + [tool for tool in own if (tool.permission or tool.name) in present]
