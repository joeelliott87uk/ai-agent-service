from dataclasses import dataclass, field
from typing import Callable, Protocol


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


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    function: Callable


@dataclass(frozen=True)
class ModelInfo:
    id: str
    provider: str
    kind: str


class Provider(Protocol):
    async def complete(self, messages: list, tools: list[Tool], system: str | None = None) -> ModelReply: ...
    async def list_models(self) -> list[ModelInfo]: ...