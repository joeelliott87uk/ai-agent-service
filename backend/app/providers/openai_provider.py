import base64
import json
import re

from dotenv import load_dotenv
from openai import AsyncOpenAI

from app.runtime import pricing, reasoning
from app.runtime.capabilities import IMAGE_GENERATION, VISION, WEB_SEARCH, capabilities_for
from app.runtime.types import ModelInfo, ModelReply, ToolCall

load_dotenv()

MODEL = "gpt-6-luna"
IMAGE_MODEL = "gpt-image-2.6-flare"

# Model families are recognised by the shape of their names, never by a list of versions, so a family released
# tomorrow is a chat model with every ability the day it appears. Only the old ones that lack something are named.
CHAT = re.compile(r"(gpt-\d|o\d|chat)")
OLDER = re.compile(r"gpt-(3|4(-|$))")  # before these models could look at pictures or search the web
NO_REASONING = re.compile(r"(gpt-[34]|chat)")  # before the setting for how hard a model thinks

KINDS = [
    ("embedding", "embedding"),
    ("moderation", "moderation"),
    ("tts", "speech"),
    ("whisper", "transcription"),
    ("transcribe", "transcription"),
    ("realtime", "realtime"),
    ("image", "image"),
    ("audio", "audio"),
    ("search", "other"),
    ("codex", "other"),
    ("live", "other"),
]


REASONING_LEVELS = ("low", "medium", "high")


def reasoning_levels(model_id, kind="chat"):
    return REASONING_LEVELS if kind == "chat" and reasons(model_id) else ()


def reasons(model_id):
    return bool(CHAT.match(model_id)) and not NO_REASONING.match(model_id)


def classify(model_id):
    for word, kind in KINDS:
        if word in model_id:
            return kind

    if CHAT.match(model_id):
        return "chat"

    return "other"


def provider_capabilities(model_id):
    capabilities = {IMAGE_GENERATION}

    if CHAT.match(model_id) and not OLDER.match(model_id):
        capabilities.update({VISION, WEB_SEARCH})

    return frozenset(capabilities)


def to_openai_tools(tools):
    return [
        {
            "type": "function",
            "name": tool.name,
            "strict": True,
            "description": tool.description,
            "parameters": tool.parameters,
        }
        for tool in tools
    ]


FOREIGN_TYPES = frozenset({"thought", "model_output", "thinking", "redacted_thinking", "text", "tool_use"})


def openai_item(item):
    """True when a saved raw item is an OpenAI Responses item, not a reply block saved by another provider."""
    if not isinstance(item, dict):
        return hasattr(item, "type")

    kind = item.get("type")

    if not isinstance(kind, str) or kind in FOREIGN_TYPES:
        return False

    if kind == "function_call":
        # Gemini Interactions also emits type="function_call", but with dict arguments and id instead of call_id.
        return (
            isinstance(item.get("call_id"), str)
            and isinstance(item.get("name"), str)
            and isinstance(item.get("arguments"), str)
        )

    return True


def to_openai_input(messages):
    items = []

    for message in messages:
        if message["role"] == "user" and message.get("images"):
            items.append({"role": "user", "content": [
                {"type": "input_text", "text": message.get("content") or ""},
                *[
                    {"type": "input_image", "image_url": f"data:image/png;base64,{image}"}
                    for image in message["images"]
                ],
            ]})
        elif message["role"] == "user":
            items.append({"role": "user", "content": message.get("content") or ""})
        elif message["role"] == "assistant":
            raw = message.get("raw") or []

            if raw and all(openai_item(item) for item in raw):
                items.extend(raw)
            else:
                if message.get("content"):
                    items.append({"role": "assistant", "content": message["content"]})

                for call in message.get("tool_calls") or []:
                    items.append({
                        "type": "function_call",
                        "call_id": call.id,
                        "name": call.name,
                        "arguments": call.arguments if isinstance(call.arguments, str) else json.dumps(call.arguments),
                    })
        elif message["role"] == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": message["tool_call_id"],
                "output": message.get("content") or "",
            })

    return items


def count(value):
    return value if isinstance(value, int) else 0


def usage_of(response):
    """How many tokens a request used, and how many of its input came from the provider cache."""
    usage = getattr(response, "usage", None)

    if usage is None:
        return None

    details = getattr(usage, "input_tokens_details", None)

    return {
        "input": count(getattr(usage, "input_tokens", 0)),
        "cached": count(getattr(details, "cached_tokens", 0)),
        "output": count(getattr(usage, "output_tokens", 0)),
    }


def parse_arguments(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


IMAGE_SIZES = {"16:9": "1536x1024", "3:2": "1536x1024", "1:1": "1024x1024", "2:3": "1024x1536", "9:16": "1024x1536"}

class OpenAIProvider:
    capabilities = frozenset({IMAGE_GENERATION})

    def __init__(self, model=MODEL):
        self.model = model
        self.capabilities = provider_capabilities(model)
        self.client = AsyncOpenAI()

    async def complete(self, messages, tools, system=None):
        options = {}
        if reasons(self.model):
            options["reasoning"] = {"effort": reasoning.current(REASONING_LEVELS) or "low"}
        if tools:
            options["tools"] = to_openai_tools(tools)
        if system:
            options["instructions"] = system

        response = await self.client.responses.create(
            model=self.model,
            input=to_openai_input(messages),
            **options,
        )

        tool_calls = [
            ToolCall(id=item.call_id, name=item.name, arguments=parse_arguments(item.arguments))
            for item in response.output
            if item.type == "function_call"
        ]

        return ModelReply(
            message=response.output_text or None,
            tool_calls=tool_calls,
            raw=list(response.output),
            usage=usage_of(response),
        )

    async def search(self, query):
        options = {}
        if reasons(self.model):
            options["reasoning"] = {"effort": "low"}

        response = await self.client.responses.create(
            model=self.model,
            input=query,
            tools=[{"type": "web_search"}],
            **options,
        )
        pricing.charge("search", self.model, response)

        sources = [
            (note.title, note.url)
            for item in response.output
            if item.type == "message"
            for part in item.content
            for note in getattr(part, "annotations", None) or []
            if note.type == "url_citation"
        ]

        return response.output_text or "", sources

    async def generate_image(self, prompt):
        result = await self.client.images.generate(
            model=IMAGE_MODEL,
            prompt=prompt,
            size="1024x1024",
            quality="low",
        )
        pricing.charge("image", IMAGE_MODEL, result)

        return base64.b64decode(result.data[0].b64_json)

    async def make_image(self, prompt, references=(), model=None, shape=None):
        """An image from a description, kept consistent with any reference pictures given as (bytes, mime type).
        shape is the proportions wanted, such as 16:9: the nearest of the three sizes this API offers is used."""
        model = model or IMAGE_MODEL
        size = IMAGE_SIZES.get(shape, "1024x1024")

        if references:
            files = [(f"reference-{number}.{mime.split('/')[-1]}", data, mime) for number, (data, mime) in enumerate(references, 1)]
            result = await self.client.images.edit(model=model, image=files, prompt=prompt, size=size, quality="low")
        else:
            result = await self.client.images.generate(model=model, prompt=prompt, size=size, quality="low")

        pricing.charge("image", model, result)

        return base64.b64decode(result.data[0].b64_json)

    async def edit_image(self, png, prompt):
        result = await self.client.images.edit(
            model=IMAGE_MODEL,
            image=("headshot.png", png, "image/png"),
            prompt=prompt,
            size="1024x1024",
            quality="low",
        )
        pricing.charge("image", IMAGE_MODEL, result)

        return base64.b64decode(result.data[0].b64_json)

    async def list_models(self):
        page = await self.client.models.list()
        models = []

        for model in sorted(page.data, key=lambda model: model.id):
            kind = classify(model.id)
            models.append(ModelInfo(
                id=model.id,
                provider="openai",
                kind=kind,
                capabilities=capabilities_for(kind, provider_capabilities(model.id)),
                reasoning=reasoning_levels(model.id, kind),
            ))

        return models
