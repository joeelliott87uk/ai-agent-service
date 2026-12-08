from dataclasses import dataclass, field


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict

@dataclass
class ModelReply:
    message: str | None = None
    tool_calls: list = field(default_factory=list)