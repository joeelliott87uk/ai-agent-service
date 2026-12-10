import os
from urllib.parse import quote

from app.runtime.types import Tool
from app.tools.workspace_tools import inside


def download_link(agent_id, relative):
    """The link the chat shows for a file in an agent's workspace. The prefix is where the frontend reaches the API."""
    prefix = os.getenv("PUBLIC_API_PREFIX", "/api").rstrip("/")

    return f"{prefix}/agents/{agent_id}/files/download?path={quote(relative, safe='/')}"


def share_file(workspace, agent_id, path):
    target = inside(workspace, path)

    if not target.exists():
        raise FileNotFoundError(f"{path} does not exist in your workspace.")

    relative = target.relative_to(inside(workspace, "")).as_posix()

    if not relative or relative == ".":
        raise ValueError("Name a file or a folder inside your workspace, not the workspace itself.")

    if target.is_dir():
        name, note = f"{target.name}.zip", "a zip of the folder"
    else:
        name, note = target.name, f"{target.stat().st_size} bytes"

    return f"Ready to download ({note}): [{name}]({download_link(agent_id, relative)}). Put this link in your reply so the user can get it."


def share_file_tool(workspace, agent_id):
    return Tool(
        name="share_file",
        description=(
            "Give the user a download link to a file or folder in your workspace. Use it for anything you made for them, "
            "such as a document, a report, an app or a zip of a project, then put the link in your reply. "
            "The user cannot see your workspace, so a file you do not share is a file they cannot get."
        ),
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string", "description": "A file or folder, relative to your workspace."}},
            "required": ["path"],
            "additionalProperties": False,
        },
        function=lambda path: share_file(workspace, agent_id, path),
        permission="read_file",
    )