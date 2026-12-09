import os
import re
from pathlib import Path

from app.runtime.types import Tool
from app.tools import file_tools, github_tools, sandbox_tools
from app.tools.file_tools import write_file_from
from app.tools.github_edit import MAX_EDITED_FILE_CHARS, apply_edits, edit_list, file_text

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


async def publish(workspace, repo, title, body, branch, folder, paths):
    """Opens a pull request from files in the workspace. The contents are read here, so they never pass through the model."""
    base = inside(workspace, folder)
    files = []

    for path in paths:
        target = inside(base, path)
        files.append({"path": target.relative_to(base).as_posix(), "content": read_text(target, path), "edits": []})

    return await github_tools.open_pull_request(repo, title, body, branch, files, limit=MAX_EDITED_FILE_CHARS)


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


def run_command_tool(workspace, ask):
    async def run(command, network, timeout_seconds):
        return await sandbox_tools.run_command(command, network, workspace=workspace, timeout=timeout_seconds or None, dev=True)

    return Tool(
        name="run_command",
        description=(
            "Run a shell command in a Linux sandbox with Python, Node and git. Your workspace is the working directory and it persists between commands, "
            "so you can clone a repo, install packages, build and run tests there. Nothing outside the workspace is touched. "
            "There is no internet unless network is true (needed for git clone, npm install, pip install). "
            "Use a Python virtual environment (python3 -m venv .venv) for pip packages. "
            f"The command stops after timeout_seconds (0 for {sandbox_tools.DEV_DEFAULT_SECONDS}, at most {sandbox_tools.DEV_MAX_SECONDS})."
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
        timeout=sandbox_tools.PULL_TIMEOUT_SECONDS + sandbox_tools.DEV_MAX_SECONDS + 60,
        needs_approval=lambda arguments: ask or bool(arguments.get("network")),
    )


def pull_request_tool(workspace):
    async def run(repo, title, body, branch, folder, paths):
        return await publish(workspace, repo, title, body, branch, folder, paths)

    return Tool(
        name="pull_request_from_workspace",
        description=(
            "Open a GitHub pull request from files in your workspace, once you have built and tested them. "
            "It reads the files itself, so do not paste their contents. It creates a new branch and never merges. Deleting files is not supported. The user is asked to approve."
        ),
        parameters={
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "The repository as owner/name."},
                "title": {"type": "string", "description": "A short pull request title."},
                "body": {"type": "string", "description": "What the change does and why."},
                "branch": {"type": "string", "description": "A short branch name. It is prefixed with agent/."},
                "folder": {"type": "string", "description": "The folder in your workspace that holds the repo checkout, or an empty string if it is the workspace itself."},
                "paths": {"type": "array", "items": {"type": "string"}, "description": "The changed or new files, relative to that folder."},
            },
            "required": ["repo", "title", "body", "branch", "folder", "paths"],
            "additionalProperties": False,
        },
        function=run,
        timeout=github_tools.TIMEOUT_SECONDS * 12,
        needs_approval=True,
        permission="open_pull_request",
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
        list_files_tool(workspace), search_files_tool(workspace), run_command_tool(workspace, ask),
        pull_request_tool(workspace),
    ]

    return [tool for tool in tools if tool.name not in REPLACED] + [tool for tool in own if (tool.permission or tool.name) in present]