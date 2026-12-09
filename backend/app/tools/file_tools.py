from pathlib import Path

from app.runtime.types import Tool

WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"
WORKSPACE.mkdir(exist_ok=True)


def read_file_from(workspace, path):
    workspace = Path(workspace).resolve()
    target = (workspace / path).resolve()

    if not target.is_relative_to(workspace):
        raise PermissionError("Access denied: files must be inside the workspace folder.")

    with open(target, encoding="utf-8") as f:
        return f.read()


def read_file(path):
    return read_file_from(WORKSPACE, path)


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


def tools_for(workspace):
    return [read_file_tool(lambda path: read_file_from(workspace, path))]


TOOLS = [read_file_tool()]