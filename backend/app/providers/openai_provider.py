import base64
import json

from dotenv import load_dotenv
from openai import AsyncOpenAI

from app.runtime import pricing, reasoning
from app.runtime.capabilities import IMAGE_GENERATION, VISION, WEB_SEARCH, capabilities_for
from app.runtime.types import ModelInfo, ModelReply, ToolCall

load_dotenv()

MODEL = "gpt-6-luna"
IMAGE_MODEL = "gpt-image-2.6-flare"

CHAT_PREFIXES = ("gpt-4", "gpt-5", "gpt-6", "o3", "chat-")
REASONING_PREFIXES = ("gpt-5", "gpt-6", "o3")
VISION_PREFIXES = ("gpt-4o", "gpt-4.1", "gpt-5", "gpt-6", "o3", "o4")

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
    return REASONING_LEVELS if kind == "chat" and model_id.startswith(REASONING_PREFIXES) else ()


def classify(model_id):
    for word, kind in KINDS:
        if word in model_id:
            return kind

    if model_id.startswith(CHAT_PREFIXES):
        return "chat"

    return "other"


def provider_capabilities(model_id):
    capabilities = {IMAGE_GENERATION}

    if model_id.startswith(VISION_PREFIXES):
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


def to_openai_input(messages):
    items = []

    for message in messages:
        if message["role"] == "user" and message.get("images"):
            items.append({"role": "user", "content": [
                {"type": "input_text", "text": message["content"]},
                *[
                    {"type": "input_image", "image_url": f"data:image/png;base64,{image}"}
                    for image in message["images"]
                ],
            ]})
        elif message["role"] == "user":
            items.append({"role": "user", "content": message["content"]})
        elif message["role"] == "assistant":
            if message.get("raw"):
                items.extend(message["raw"])
            elif message.get("content"):
                items.append({"role": "assistant", "content": message["content"]})
        elif message["role"] == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": message["tool_call_id"],
                "output": message["content"],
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


class OpenAIProvider:
    capabilities = frozenset({IMAGE_GENERATION})

    def __init__(self, model=MODEL):
        self.model = model
        self.capabilities = provider_capabilities(model)
        self.client = AsyncOpenAI()

    async def complete(self, messages, tools, system=None):
        options = {}
        if self.model.startswith(REASONING_PREFIXES):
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
        if self.model.startswith(REASONING_PREFIXES):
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