import logging
import os

from anthropic import AsyncAnthropic, BadRequestError
from dotenv import load_dotenv

from app.runtime import pricing, reasoning
from app.runtime.capabilities import VISION, WEB_SEARCH, capabilities_for
from app.runtime.types import STALE, ModelInfo, ModelReply, ToolCall, forget_thinking

load_dotenv()

LOG = logging.getLogger("uvicorn.error")

MODEL = "claude-haiku-5-5"
SEARCH_TOOL = "web_search_20250305"
DEFAULT_MAX_TOKENS = 32_000  # per reply, thinking included, lowered for a model that cannot write that much. The MAX_OUTPUT_TOKENS setting changes it
CUT_OFF_NOTE = "\n[The reply reached the output limit and was cut off.]"

# What the models list says about each model, filled in when the models are listed, so nothing here needs to name a model.
KNOWN = {}


def max_output_tokens(model_id):
    try:
        wanted = int(os.getenv("MAX_OUTPUT_TOKENS") or DEFAULT_MAX_TOKENS)
    except ValueError:
        wanted = DEFAULT_MAX_TOKENS

    limit = KNOWN.get(model_id, {}).get("max_tokens")

    return min(wanted, limit) if isinstance(limit, int) and limit > 0 else wanted


def supported(capability):
    """True when the models list says a capability is supported. Missing information counts as supported, because
    a request that uses something a model cannot do is refused with a clear error, whereas a hidden feature is a mystery."""
    return getattr(capability, "supported", True) is not False


def provider_capabilities(model_id):
    info = KNOWN.get(model_id, {})
    capabilities = set()

    if info.get("vision", True):
        capabilities.add(VISION)

    if info.get("search", True):
        capabilities.add(WEB_SEARCH)

    return frozenset(capabilities)


def thinking_options(model_id, max_tokens):
    """The thinking settings for a request, chosen from what the models list says this model supports, so a new model gets
    the best mode it offers with no code change. THINKING=off turns it off. THINKING_EFFORT (low, medium, high, xhigh, max) sets how hard it thinks."""
    if (os.getenv("THINKING") or "on").lower() in ("off", "0", "false", "no"):
        return {}

    info = KNOWN.get(model_id, {})
    options = {}

    if info.get("adaptive", True):
        options["thinking"] = {"type": "adaptive"}
    elif info.get("enabled") and max_tokens > 2048:
        options["thinking"] = {"type": "enabled", "budget_tokens": min(16_000, max_tokens // 2)}
    else:
        return {}

    levels = info.get("efforts")
    wanted = reasoning.current(levels or ()) or (os.getenv("THINKING_EFFORT") or "high").lower()

    if options["thinking"]["type"] == "adaptive" and (levels is None or wanted in levels):
        options["output_config"] = {"effort": wanted}

    return options


def to_claude_tools(tools):
    return [{"name": tool.name, "description": tool.description, "input_schema": tool.parameters} for tool in tools]


def kept_blocks(raw, thinking=True):
    """The model's own reply blocks, thinking included, as they must be sent back. Claude signs its thinking against everything
    that came before it, so a thinking block is sent back exactly as it was, or not at all: a reply whose earlier
    conversation has since been changed is sent without its thinking, because Claude would refuse the whole request."""
    blocks = []

    for block in raw or []:
        if not isinstance(block, dict):
            continue

        kind = block.get("type")

        if kind in ("thinking", "redacted_thinking") and not thinking:
            continue

        if kind == "thinking" and block.get("signature"):
            blocks.append({"type": "thinking", "thinking": block.get("thinking") or "", "signature": block["signature"]})
        elif kind == "redacted_thinking":
            blocks.append({"type": "redacted_thinking", "data": block.get("data") or ""})
        elif kind == "text" and block.get("text"):
            blocks.append({"type": "text", "text": block["text"]})
        elif kind == "tool_use":
            blocks.append({"type": "tool_use", "id": block["id"], "name": block["name"], "input": block.get("input") or {}})

    return blocks


def to_claude_messages(messages, thinking=True):
    """The conversation in Claude's shape. Results of tool calls go in a user turn, ahead of anything else in it, and
    turns of the same speaker are joined. The last block is marked so the provider's cache covers the whole conversation so far."""
    turns = []

    def add(role, blocks):
        if not blocks:
            return

        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": list(blocks)})

    for message in messages:
        role = message["role"]

        if role == "user":
            blocks = [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": image}}
                for image in message.get("images") or []
            ]

            if message.get("content"):
                blocks.append({"type": "text", "text": message["content"]})

            add("user", blocks)
        elif role == "assistant":
            blocks = kept_blocks(message.get("raw"), thinking and not message.get(STALE))

            if not blocks:
                blocks = [{"type": "text", "text": message["content"]}] if message.get("content") else []
                blocks += [
                    {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments if isinstance(call.arguments, dict) else {}}
                    for call in message.get("tool_calls") or []
                ]

            add("assistant", blocks)
        elif role == "tool":
            add("user", [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": message["content"] or "(no output)"}])

    if turns:
        turns[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}

    return turns


def count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def usage_of(response):
    """Tokens used, in the same shape the other providers report them. Claude reports cached input and the tokens that were
    just written to the cache separately from plain input, so they are added back together here."""
    usage = getattr(response, "usage", None)

    if usage is None:
        return None

    read = count(getattr(usage, "cache_read_input_tokens", 0))
    written = count(getattr(usage, "cache_creation_input_tokens", 0))

    return {
        "input": count(getattr(usage, "input_tokens", 0)) + read + written,
        "cached": read,
        "output": count(getattr(usage, "output_tokens", 0)),
        "written": written,
    }


def search_sources(response):
    found = {}

    for block in response.content:
        if block.type == "web_search_tool_result" and isinstance(block.content, list):
            for result in block.content:
                found.setdefault(result.url, result.title)
        elif block.type == "text":
            for citation in getattr(block, "citations", None) or []:
                found.setdefault(citation.url, citation.title)

    return [(title, url) for url, title in found.items()]


class AnthropicProvider:
    capabilities = frozenset()

    def __init__(self, model=MODEL):
        self.model = model
        self.capabilities = provider_capabilities(model)
        self.client = AsyncAnthropic()

    async def complete(self, messages, tools, system=None):
        options = {}

        if tools:
            options["tools"] = to_claude_tools(tools)

        if system:
            options["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]

        max_tokens = max_output_tokens(self.model)

        try:
            response = await self.ask(messages, max_tokens, options)
        except BadRequestError as error:
            if "thinking" not in str(error) or "signature" not in str(error):
                raise

            # Claude refused its own earlier reasoning because something before it has changed. The conversation is sent once
            # more without any earlier reasoning, and stays that way, so one changed message never ends a job
            LOG.warning("Claude refused earlier thinking, so the conversation was sent again without it: %s", str(error)[:200])
            forget_thinking(messages)
            response = await self.ask(messages, max_tokens, options)

        raw = [block.model_dump(mode="json", exclude_none=True) for block in response.content]
        text = "".join(block.text for block in response.content if block.type == "text")
        calls = [
            ToolCall(id=block.id, name=block.name, arguments=dict(block.input))
            for block in response.content
            if block.type == "tool_use"
        ]

        if response.stop_reason == "max_tokens":
            # A tool call cut off part way is incomplete, so none is acted on
            return ModelReply(message=(text + CUT_OFF_NOTE).strip(), usage=usage_of(response))

        if response.stop_reason == "refusal" and not text and not calls:
            text = "The model declined to continue with this request."

        return ModelReply(message=text or None, tool_calls=calls, raw=raw, usage=usage_of(response))

    async def ask(self, messages, max_tokens, options):
        # Streamed, because a long reply with thinking can take minutes and a plain request is refused for that. Only the finished reply is used
        async with self.client.messages.stream(
            model=self.model,
            max_tokens=max_tokens,
            messages=to_claude_messages(messages),
            **thinking_options(self.model, max_tokens),
            **options,
        ) as stream:
            return await stream.get_final_message()

    async def search(self, query):
        response = await self.client.messages.create(
            model=self.model,
            max_tokens=4096,
            messages=[{"role": "user", "content": query}],
            tools=[{"type": SEARCH_TOOL, "name": "web_search", "max_uses": 5}],
        )
        searches = getattr(getattr(getattr(response, "usage", None), "server_tool_use", None), "web_search_requests", None)
        pricing.charge("search", self.model, response, count=searches if isinstance(searches, int) and searches > 0 else 1)

        return "".join(block.text for block in response.content if block.type == "text"), search_sources(response)

    async def list_models(self):
        if not os.getenv("ANTHROPIC_API_KEY"):
            return []  # no key set: Claude is simply not offered, with no error to log every half minute

        models = []

        async for model in self.client.models.list(limit=1000):
            if getattr(model, "lifecycle", None) == "retired":
                continue

            caps = getattr(model, "capabilities", None)
            types = getattr(getattr(caps, "thinking", None), "types", None)
            effort = getattr(caps, "effort", None)
            KNOWN[model.id] = {
                "adaptive": supported(getattr(types, "adaptive", None)) if types else True,
                "enabled": supported(getattr(types, "enabled", None)) if types else False,
                "efforts": [level for level in ("low", "medium", "high", "xhigh", "max") if supported(getattr(effort, level, None)) and getattr(effort, level, None) is not None] if effort and effort.supported else ([] if effort else None),
                "max_tokens": getattr(model, "max_tokens", None),
                "vision": supported(getattr(caps, "image_input", None)),
                "search": supported(getattr(caps, "server_tools", None)),
            }
            models.append(ModelInfo(
                id=model.id, provider="anthropic", kind="chat", capabilities=capabilities_for("chat", provider_capabilities(model.id)),
                reasoning=tuple(KNOWN[model.id]["efforts"] or ()) if KNOWN[model.id]["adaptive"] else (),
            ))

        return sorted(models, key=lambda model: model.id)
