import json

from dotenv import load_dotenv
from openai import AsyncOpenAI

from app.runtime.types import ModelInfo, ModelReply, ToolCall

load_dotenv()

MODEL = "gpt-6-luna"
IMAGE_MODEL = "gpt-image-2.6-flare"

CHAT_PREFIXES = ("gpt-4", "gpt-5", "gpt-6", "o3", "chat-")
REASONING_PREFIXES = ("gpt-5", "gpt-6", "o3")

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


def classify(model_id):
    for word, kind in KINDS:
        if word in model_id:
            return kind

    if model_id.startswith(CHAT_PREFIXES):
        return "chat"

    return "other"


def to_openai_tools(tools):
    converted = [
        {
            "type": "function",
            "name": tool.name,
            "strict": True,
            "description": tool.description,
            "parameters": tool.parameters,
        }
        for tool in tools
    ]
    converted.append({"type": "image_generation", "model": IMAGE_MODEL})
    return converted


def to_openai_input(messages):
    items = []

    for message in messages:
        if message["role"] == "user":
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


class OpenAIProvider:
    def __init__(self, model=MODEL):
        self.model = model
        self.client = AsyncOpenAI()

    async def complete(self, messages, tools, system=None):
        options = {}
        if self.model.startswith(REASONING_PREFIXES):
            options["reasoning"] = {"effort": "low"}
        if system:
            options["instructions"] = system

        response = await self.client.responses.create(
            model=self.model,
            tools=to_openai_tools(tools),
            input=to_openai_input(messages),
            **options,
        )

        tool_calls = [
            ToolCall(id=item.call_id, name=item.name, arguments=json.loads(item.arguments))
            for item in response.output
            if item.type == "function_call"
        ]
        images = [
            item.result
            for item in response.output
            if item.type == "image_generation_call" and item.result
        ]

        return ModelReply(
            message=response.output_text or None,
            tool_calls=tool_calls,
            image=images[0] if images else None,
            raw=list(response.output),
        )

    async def list_models(self):
        page = await self.client.models.list()
        return [
            ModelInfo(id=model.id, provider="openai", kind=classify(model.id))
            for model in sorted(page.data, key=lambda model: model.id)
        ]