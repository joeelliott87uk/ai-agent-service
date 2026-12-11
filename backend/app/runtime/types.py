from dataclasses import dataclass, field
from typing import Callable, Protocol

from jsonschema import Draft202012Validator


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class ModelReply:
    message: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    image: str | None = None
    raw: list | None = None
    usage: dict | None = None  # input, cached and output token counts, when the provider reports them


@dataclass
class ToolResult:
    text: str
    image: str | None = None
    look: bool = False  # True when the model itself should see the image, not only the user


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    function: Callable
    timeout: float | None = None
    needs_approval: bool | Callable = False  # or a function of the call's arguments, for a tool that only sometimes asks
    permission: str | None = None  # the catalog tool that allows this one, when it is a part of a bigger tool
    parallel: bool = False  # True when calls to it in one turn can safely run at the same time as each other

    def __post_init__(self):
        Draft202012Validator.check_schema(self.parameters)


@dataclass(frozen=True)
class ModelInfo:
    id: str
    provider: str
    kind: str
    capabilities: tuple[str, ...] = ()
    reasoning: tuple[str, ...] = ()  # the reasoning levels the model offers, lowest first, or none when it has no setting for it


class Provider(Protocol):
    async def complete(self, messages: list, tools: list[Tool], system: str | None = None) -> ModelReply: ...
    async def list_models(self) -> list[ModelInfo]: ...
