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
    views: list | None = None  # more pictures for the model alone to look at, such as ones it asked to compare. The user is not shown these


def closed(shape):
    """A tool's arguments in the one shape every provider's models accept: each object takes only the properties it
    names and requires all of them, and one that was optional may be given as null instead of left out. Providers
    differ in how loose a shape they take, and the strictest refuses a whole request over one loose tool, so every tool
    is put in this shape as it is made, however it was written. A shape already like this comes back unchanged."""
    if not isinstance(shape, dict):
        return shape

    made = dict(shape)

    if made.get("type") == "object" or "properties" in made:
        properties = {name: closed(inner) for name, inner in (made.get("properties") or {}).items()}
        required = list(made.get("required") or [])

        for name, inner in properties.items():
            if name not in required and isinstance(inner, dict):
                kind = inner.get("type")

                if isinstance(kind, str):
                    inner = {**inner, "type": [kind, "null"]}
                elif isinstance(kind, list) and "null" not in kind:
                    inner = {**inner, "type": [*kind, "null"]}

                if "enum" in inner and None not in inner["enum"]:
                    inner = {**inner, "enum": [*inner["enum"], None]}

                properties[name] = inner

        made.update(type="object", properties=properties, required=[*required, *[name for name in properties if name not in required]], additionalProperties=False)

    if isinstance(made.get("items"), dict):
        made["items"] = closed(made["items"])

    return made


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
        self.parameters = closed(self.parameters)
        Draft202012Validator.check_schema(self.parameters)


@dataclass(frozen=True)
class ModelInfo:
    id: str
    provider: str
    kind: str
    capabilities: tuple[str, ...] = ()
    reasoning: tuple[str, ...] = ()  # the reasoning levels the model offers, lowest first, or none when it has no setting for it
    adult: bool = False  # True only when the provider says this model may be sent adult content and write it. Anything else counts as not allowed
    context: int | None = None  # how many tokens the model takes at once, when the provider's list says


class Provider(Protocol):
    async def complete(self, messages: list, tools: list[Tool], system: str | None = None) -> ModelReply: ...
    async def list_models(self) -> list[ModelInfo]: ...


STALE = "stale_thinking"  # set on a model reply whose private reasoning can no longer be sent back, because something before it was changed


def forget_thinking(messages, start=0):
    """Marks every model reply from a point on, so its private reasoning is left out when the conversation is next sent.
    Some models sign their reasoning against everything that came before it, and refuse the whole request if any of that
    has changed since. The reply's words and its tool calls are kept: only the reasoning goes."""
    for message in messages[start:]:
        if message["role"] == "assistant" and message.get("raw"):
            message[STALE] = True
