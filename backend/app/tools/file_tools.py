from pathlib import Path

from app.runtime import locks
from app.runtime.types import Tool

WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"
WORKSPACE.mkdir(exist_ok=True)

MAX_WRITE_CHARS = 200_000


def read_file_from(workspace, path):
    workspace = Path(workspace).resolve()
    target = (workspace / path).resolve()

    if not target.is_relative_to(workspace):
        raise PermissionError("Access denied: files must be inside the workspace folder.")

    with open(target, encoding="utf-8") as f:
        return f.read()


def read_file(path):
    return read_file_from(WORKSPACE, path)


def write_file_from(workspace, path, content, overwrite):
    workspace = Path(workspace).resolve()
    target = (workspace / path).resolve()

    if target == workspace or not target.is_relative_to(workspace):
        raise PermissionError("Access denied: files must be inside the workspace folder.")

    locks.check(workspace, target)  # what the owner has locked is never written over

    if len(content) > MAX_WRITE_CHARS:
        raise ValueError(f"Content is too long: the limit is {MAX_WRITE_CHARS} characters.")

    if target.is_dir():
        raise IsADirectoryError(f"{path} is a folder, not a file.")

    if target.exists() and not overwrite:
        raise FileExistsError(f"{path} already exists. Set overwrite to true to replace it.")

    target.parent.mkdir(parents=True, exist_ok=True)

    with open(target, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)

    return f"Wrote {len(content.encode('utf-8'))} bytes to {path}."


def write_file(path, content, overwrite):
    return write_file_from(WORKSPACE, path, content, overwrite)


def read_file_tool(function=read_file):
    return Tool(
        name="read_file",
        description="Read a text file from the workspace folder and return its contents. Paths are relative to the workspace, for example notes.txt. Use this when the user asks about a file.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path of the file to read, relative to the workspace folder.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        function=function,
    )


def write_file_tool(function=write_file):
    return Tool(
        name="write_file",
        needs_approval=True,
        description="Write a text file in the workspace folder, creating any missing folders. Paths are relative to the workspace, for example notes/todo.txt. Only use this when the user asks you to create or change a file.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path of the file to write, relative to the workspace folder.",
                },
                "content": {
                    "type": "string",
                    "description": "The full text to put in the file.",
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "True to replace the file if it already exists, false to fail instead.",
                },
            },
            "required": ["path", "content", "overwrite"],
            "additionalProperties": False,
        },
        function=function,
    )


def tools_for(workspace):
    return [read_file_tool(lambda path: read_file_from(workspace, path))]


TOOLS = [read_file_tool()]