from pathlib import Path

from app.runtime.types import Tool

WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"
WORKSPACE.mkdir(exist_ok=True)


def read_file(path):
    target = (WORKSPACE / path).resolve()

    if not target.is_relative_to(WORKSPACE):
        raise PermissionError("Access denied: files must be inside the workspace folder.")

    with open(target, encoding="utf-8") as f:
        return f.read()


TOOLS = [
    Tool(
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
        function=read_file,
    ),
]