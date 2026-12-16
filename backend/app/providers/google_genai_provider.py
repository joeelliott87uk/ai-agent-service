import asyncio
import re

from dotenv import load_dotenv
from google import genai
from google.genai import types

from app.runtime import pricing, reasoning
from app.runtime.capabilities import IMAGE_GENERATION, VISION, WEB_SEARCH, capabilities_for
from app.runtime.types import ModelInfo, ModelReply, ToolCall

load_dotenv()

MODEL = "gemini-3.5-flash"
IMAGE_MODEL = "gemini-3.1-flash-image"

KINDS = [
    ("image", "image"),
    ("nano-banana", "image"),
    ("deep-research", "other"),
    ("antigravity", "other"),
    ("tts", "speech"),
    ("audio", "audio"),
    ("live", "other"),
]


# Families that answer questions but do not run an agent's tools. Every other model that generates content is a chat
# model, so a family released tomorrow is offered the day it appears, with every ability.
NOT_AGENTS = ("gemma",)


def classify(model_id, actions):
    if "embedContent" in actions:
        return "embedding"

    if "generateContent" not in actions:
        return "other"

    for word, kind in KINDS:
        if word in model_id:
            return kind

    return "other" if model_id.startswith(NOT_AGENTS) else "chat"


def clean_schema(schema):
    if isinstance(schema, dict):
        return {
            key: clean_schema(value)
            for key, value in schema.items()
            if key != "additionalProperties"
        }
    if isinstance(schema, list):
        return [clean_schema(item) for item in schema]
    return schema


def to_gemini_tools(tools):
    return [
        {
            "type": "function",
            "name": tool.name,
            "description": tool.description,
            "parameters": clean_schema(tool.parameters),
        }
        for tool in tools
    ]


# Types that belong to Gemini Content parts or other providers' raw blocks, never to Gemini Interactions Step items.
CONTENT_TYPES = frozenset({"audio", "document", "image", "text", "video"})
FOREIGN_TYPES = frozenset({"thinking", "redacted_thinking", "tool_use", "reasoning", "message"})


def gemini_step(item):
    """True when a saved raw item is a Gemini Interactions step, not a reply block saved by another provider."""
    if not isinstance(item, dict):
        return False

    kind = item.get("type")

    if not isinstance(kind, str) or kind in CONTENT_TYPES or kind in FOREIGN_TYPES:
        return False

    if kind == "function_call":
        # OpenAI Responses also emits type="function_call", but with call_id and JSON-string arguments.
        return (
            isinstance(item.get("id"), str)
            and isinstance(item.get("name"), str)
            and isinstance(item.get("arguments"), dict)
            and "call_id" not in item
        )

    if kind == "model_output":
        return item.get("content") is None or isinstance(item.get("content"), list)

    return True


def to_gemini_input(messages):
    steps = []
    tool_names = {}

    for message in messages:
        if message["role"] == "user":
            steps.append({
                "type": "user_input",
                "content": [
                    {"type": "text", "text": message.get("content") or ""},
                    *[
                        {"type": "image", "data": image, "mime_type": "image/png"}
                        for image in message.get("images") or []
                    ],
                ],
            })
        elif message["role"] == "assistant":
            for call in message.get("tool_calls") or []:
                tool_names[call.id] = call.name

            raw = message.get("raw") or []

            if raw and all(gemini_step(item) for item in raw):
                steps.extend(raw)
            else:
                if message.get("content"):
                    steps.append({
                        "type": "model_output",
                        "content": [{"type": "text", "text": message["content"]}],
                    })

                for call in message.get("tool_calls") or []:
                    steps.append({
                        "type": "function_call",
                        "id": call.id,
                        "name": call.name,
                        "arguments": call.arguments if isinstance(call.arguments, dict) else {},
                    })
        elif message["role"] == "tool":
            steps.append({
                "type": "function_result",
                "name": tool_names.get(message["tool_call_id"], ""),
                "call_id": message["tool_call_id"],
                "result": [{"type": "text", "text": message.get("content") or ""}],
            })

    return steps


def provider_capabilities(model_id):
    capabilities = {IMAGE_GENERATION}

    if not model_id.startswith(NOT_AGENTS):
        capabilities.update({VISION, WEB_SEARCH})

    return frozenset(capabilities)


THINKING_LEVELS = ("low", "medium", "high")


def thinking_levels(model_id, kind="chat"):
    """Gemini 3 and later take a thinking level. Earlier ones use a token budget instead, which is not offered here."""
    match = re.match(r"gemini-(\d+)", model_id)

    return THINKING_LEVELS if kind == "chat" and match and int(match.group(1)) >= 3 else ()


def first_image(response):
    for part in response.parts or []:
        if part.inline_data and part.inline_data.data:
            return part.inline_data.data

    raise RuntimeError("Google did not return an image")


def grounded_sources(response):
    sources = []

    for candidate in response.candidates or []:
        metadata = candidate.grounding_metadata

        for chunk in (metadata.grounding_chunks if metadata else None) or []:
            if chunk.web and chunk.web.uri:
                sources.append((chunk.web.title, chunk.web.uri))

    return sources


def usage_of(interaction):
    """How many tokens a request used, in the same shape the OpenAI provider reports them. Thinking is billed as output,
    and tokens a tool added to the prompt are billed as input."""
    usage = getattr(interaction, "usage", None)

    if usage is None:
        return None

    def count(name):
        value = getattr(usage, name, 0)

        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    found = {
        "input": count("total_input_tokens") + count("total_tool_use_tokens"),
        "cached": count("total_cached_tokens"),
        "output": count("total_output_tokens") + count("total_thought_tokens"),
    }

    return found if any(found.values()) else None


def shaped(shape):
    """The request setting that asks for a picture of given proportions, or None when no shape was asked for or this version of the library has no such setting."""
    if not shape or not hasattr(types, "ImageConfig"):
        return None

    return types.GenerateContentConfig(image_config=types.ImageConfig(aspect_ratio=shape))


def whole(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


class GoogleProvider:
    capabilities = frozenset({IMAGE_GENERATION})

    def __init__(self, model=MODEL):
        self.model = model
        self.capabilities = provider_capabilities(model)
        self.client = genai.Client()

    async def complete(self, messages, tools, system=None):
        options = {}
        if tools:
            options["tools"] = to_gemini_tools(tools)
        if system:
            options["system_instruction"] = system

        level = reasoning.current(thinking_levels(self.model))
        if level:
            options["generation_config"] = {"thinking_level": level}

        interaction = await self.client.aio.interactions.create(
            model=self.model,
            input=to_gemini_input(messages),
            store=False,
            **options,
        )

        tool_calls = [
            ToolCall(id=step.id, name=step.name, arguments=dict(step.arguments))
            for step in interaction.steps
            if step.type == "function_call"
        ]

        return ModelReply(
            message=interaction.output_text or None,
            tool_calls=tool_calls,
            raw=[step.model_dump() for step in interaction.steps],
            usage=usage_of(interaction),
        )

    async def list_models(self):
        found = await asyncio.to_thread(lambda: list(self.client.models.list()))
        models = []

        for model in sorted(found, key=lambda model: model.name):
            model_id = model.name.removeprefix("models/")
            kind = classify(model_id, model.supported_actions or [])
            models.append(ModelInfo(
                id=model_id,
                provider="google",
                kind=kind,
                capabilities=capabilities_for(kind, provider_capabilities(model_id)),
                reasoning=thinking_levels(model_id, kind),
                context=whole(getattr(model, "input_token_limit", None)),
            ))

        return models

    async def generate_image(self, prompt):
        response = await self.client.aio.models.generate_content(
            model=IMAGE_MODEL,
            contents=[prompt],
        )
        pricing.charge("image", IMAGE_MODEL, response)

        return first_image(response)

    async def make_image(self, prompt, references=(), model=None, shape=None):
        """An image from a description, kept consistent with any reference pictures given as (bytes, mime type).
        shape is the proportions wanted, such as 16:9. A model that does not take a shape still makes the picture, in its own."""
        model = model or IMAGE_MODEL
        parts = [types.Part.from_bytes(data=data, mime_type=mime) for data, mime in references]
        config = shaped(shape)

        try:
            response = await self.client.aio.models.generate_content(model=model, contents=[*parts, prompt], **({"config": config} if config else {}))
        except Exception as error:
            if config is None or not any(word in str(error).lower() for word in ("aspect", "image_config", "imageconfig")):
                raise

            response = await self.client.aio.models.generate_content(model=model, contents=[*parts, prompt])

        pricing.charge("image", model, response)

        return first_image(response)

    async def edit_image(self, png, prompt):
        response = await self.client.aio.models.generate_content(
            model=IMAGE_MODEL,
            contents=[types.Part.from_bytes(data=png, mime_type="image/png"), prompt],
        )
        pricing.charge("image", IMAGE_MODEL, response)

        return first_image(response)

    async def search(self, query):
        response = await self.client.aio.models.generate_content(
            model=self.model,
            contents=query,
            config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())]),
        )
        pricing.charge("search", self.model, response)

        return response.text or "", grounded_sources(response)
