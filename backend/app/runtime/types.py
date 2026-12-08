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


class Provider(Protocol):
    async def complete(self, messages: list, tools: list[Tool]) -> ModelReply: ...