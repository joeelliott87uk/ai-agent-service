from dataclasses import dataclass
from typing import Callable

from app.runtime.capabilities import IMAGE_GENERATION, TOOL_USE, VISION, WEB_SEARCH, capabilities_for
from app.tools.browser_tools import screenshot_tool
from app.tools.file_tools import read_file_tool, write_file_tool
from app.tools.github_tools import github_issues_tool, github_read_tool, open_pull_request_tool
from app.tools.image_tools import generate_image_tool
from app.tools.memory_tools import recall_tool, remember_tool
from app.tools.sandbox_tools import run_command_tool
from app.tools.web_tools import web_fetch_tool, web_search_tool
from app.tools.workspace_tools import with_workspace


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    requires: str
    build: Callable
    needs_notebook: bool = False


def image_tool(provider, portrait):
    """With a headshot and a provider that can edit images, the agent may draw itself from that headshot."""
    edit = getattr(provider, "edit_image", None)

    return generate_image_tool(provider.generate_image, edit if portrait else None, portrait)


CATALOG = [
    ToolSpec(
        name="read_file",
        description="Read text files from the workspace folder.",
        requires=TOOL_USE,
        build=lambda provider, notebook, portrait: read_file_tool(),
    ),
    ToolSpec(
        name="write_file",
        description="Create or change text files in the workspace folder.",
        requires=TOOL_USE,
        build=lambda provider, notebook, portrait: write_file_tool(),
    ),
    ToolSpec(
        name="web_fetch",
        description="Read the text of a public web page.",
        requires=TOOL_USE,
        build=lambda provider, notebook, portrait: web_fetch_tool(),
    ),
    ToolSpec(
        name="web_search",
        description="Search the web and get a summary with sources.",
        requires=WEB_SEARCH,
        build=lambda provider, notebook, portrait: web_search_tool(provider.search),
    ),
    ToolSpec(
        name="generate_image",
        description="Generate an image and show it in the chat.",
        requires=IMAGE_GENERATION,
        build=lambda provider, notebook, portrait: image_tool(provider, portrait),
    ),
    ToolSpec(
        name="remember",
        description="Save a short note to remember in future chats.",
        requires=TOOL_USE,
        build=lambda provider, notebook, portrait: remember_tool(notebook),
        needs_notebook=True,
    ),
    ToolSpec(
        name="recall",
        description="Search saved notes and past chats.",
        requires=TOOL_USE,
        build=lambda provider, notebook, portrait: recall_tool(notebook),
        needs_notebook=True,
    ),
    ToolSpec(
        name="github_read",
        description="Read a GitHub repository: overview, folders and files.",
        requires=TOOL_USE,
        build=lambda provider, notebook, portrait: github_read_tool(),
    ),
    ToolSpec(
        name="github_issues",
        description="List and read a repository's issues and pull requests.",
        requires=TOOL_USE,
        build=lambda provider, notebook, portrait: github_issues_tool(),
    ),
    ToolSpec(
        name="open_pull_request",
        description="Propose changes to a GitHub repo as a pull request (asks you first, never merges).",
        requires=TOOL_USE,
        build=lambda provider, notebook, portrait: open_pull_request_tool(),
    ),
    ToolSpec(
        name="screenshot",
        description="Open a web page in a browser and look at a screenshot of it.",
        requires=VISION,
        build=lambda provider, notebook, portrait: screenshot_tool(),
    ),
    ToolSpec(
        name="run_command",
        description="Run a command in a Docker sandbox with no internet by default (asks you first).",
        requires=TOOL_USE,
        build=lambda provider, notebook, portrait: run_command_tool(),
    ),
]


def tool_names():
    return [spec.name for spec in CATALOG]


# Tools that only look and never change anything, so several calls in one turn can run at the same time
SIDE_BY_SIDE = frozenset({"read_file", "list_files", "search_files", "web_fetch", "web_search", "github_read", "github_issues", "server_logs"})


def build_tools(provider, notebook=None, portrait=None, workspace=None, trusted=False):
    tools = catalog_tools(provider, notebook, portrait)
    tools = tools if workspace is None else with_workspace(tools, workspace, trusted)

    for tool in tools:
        tool.parallel = tool.name in SIDE_BY_SIDE

    return tools


def catalog_tools(provider, notebook=None, portrait=None):
    capabilities = capabilities_for("chat", getattr(provider, "capabilities", ()))

    return [
        spec.build(provider, notebook, portrait)
        for spec in CATALOG
        if spec.requires in capabilities and (notebook is not None or not spec.needs_notebook)
    ]
