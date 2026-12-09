from dataclasses import dataclass
from typing import Callable

from app.runtime.capabilities import IMAGE_GENERATION, TOOL_USE, capabilities_for
from app.tools.file_tools import read_file_tool
from app.tools.image_tools import generate_image_tool


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    requires: str
    build: Callable


CATALOG = [
    ToolSpec(
        name="read_file",
        description="Read text files from the workspace folder.",
        requires=TOOL_USE,
        build=lambda provider: read_file_tool(),
    ),
    ToolSpec(
        name="generate_image",
        description="Generate an image and show it in the chat.",
        requires=IMAGE_GENERATION,
        build=lambda provider: generate_image_tool(provider.generate_image),
    ),
]


def tool_names():
    return [spec.name for spec in CATALOG]


def build_tools(provider):
    capabilities = capabilities_for("chat", getattr(provider, "capabilities", ()))

    return [spec.build(provider) for spec in CATALOG if spec.requires in capabilities]
