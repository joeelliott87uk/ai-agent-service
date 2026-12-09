import asyncio

from dotenv import load_dotenv
from google import genai

from app.runtime.types import ModelInfo, ModelReply, ToolCall

load_dotenv()

MODEL = "gemini-3.5-flash"

KINDS = [
    ("image", "image"),
    ("nano-banana", "image"),
    ("deep-research", "other"),
    ("antigravity", "other"),
]


def classify(model_id, actions):
    if "embedContent" in actions:
        return "embedding"

    if "generateContent" not in actions:
        return "other"

    for word, kind in KINDS:
        if word in model_id:
            return kind

    if model_id.startswith("gemini-"):
        return "chat"

    return "other"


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


def to_gemini_input(messages):
    steps = []
    tool_names = {}

    for message in messages:
        if message["role"] == "user":
            steps.append({
                "type": "user_input",
                "content": [{"type": "text", "text": message["content"]}],
            })
        elif message["role"] == "assistant":
            for call in message.get("tool_calls") or []:
                tool_names[call.id] = call.name

            if message.get("raw"):
                steps.extend(message["raw"])
            elif message.get("content"):
                steps.append({
                    "type": "model_output",
                    "content": [{"type": "text", "text": message["content"]}],
                })
        elif message["role"] == "tool":
            steps.append({
                "type": "function_result",
                "name": tool_names.get(message["tool_call_id"], ""),
                "call_id": message["tool_call_id"],
                "result": [{"type": "text", "text": message["content"]}],
            })

    return steps


class GoogleProvider:
    def __init__(self, model=MODEL):
        self.model = model
        self.client = genai.Client()

    async def complete(self, messages, tools, system=None):
        options = {}
        if tools:
            options["tools"] = to_gemini_tools(tools)
        if system:
            options["system_instruction"] = system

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
        )

    async def list_models(self):
        models = await asyncio.to_thread(lambda: list(self.client.models.list()))
        return [
            ModelInfo(
                id=model.name.removeprefix("models/"),
                provider="google",
                kind=classify(model.name.removeprefix("models/"), model.supported_actions or []),
            )
            for model in sorted(models, key=lambda model: model.name)
        ]