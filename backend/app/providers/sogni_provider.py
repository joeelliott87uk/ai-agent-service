"""Sogni: chat models and image models on one key, with a content filter that each request can turn off.

Nothing here names a chat model. The models, and how much each can take at once, are read from Sogni's own list. Every
one of them takes the standard tools as they are. An agent on one of these models gets its pictures from Sogni too."""
import asyncio
import base64
import io
import json
import math
import os
import re
import uuid

import httpx
from dotenv import load_dotenv
from PIL import Image

from app.runtime import content, pricing, reasoning
from app.runtime.capabilities import IMAGE_GENERATION, VISION, capabilities_for
from app.runtime.types import STALE, ModelInfo, ModelReply, ToolCall

load_dotenv()

API = "https://api.sogni.ai"
IMAGE_MODEL = "seedream-5-0-pro-uncensored"  # what an agent on a Sogni model draws with. SOGNI_IMAGE_MODEL in .env names another
TIMEOUT_SECONDS = 600  # a model thinking hard can take minutes to answer
IMAGE_WAIT_SECONDS = 300  # how long a picture may take before it is given up on
POLL_SECONDS = 2
EFFORTS = ("minimal", "low", "medium", "high")
LONGEST_SIDE = 1024  # the largest picture a Sogni chat model is shown. A bigger one is scaled down first
IMAGE_SIDE = 1536  # a square picture is this many pixels each way. Other shapes cover the same area
MOST_REFERENCES = 10
THINKING = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)
DONE = {"completed", "partial_failure", "failed", "cancelled", "waiting_for_user"}
LIMITS = {"4202": "daily", "4203": "monthly", "4204": "lifetime"}
CONSENT = "4103"
WAITING = {
    "insufficient_credit": "the Sogni account does not have enough credit for it",
    "safety_review_required": "Sogni held it for a safety review",
    "cost_approval_required": "Sogni is waiting for its cost to be approved",
}

# What Sogni's list said about each model, filled in when the models are listed
KNOWN = {}


class ProviderError(RuntimeError):
    """Sogni refused or failed a request. It carries the status, so the run knows whether to wait and try again."""

    def __init__(self, status_code, text):
        super().__init__(text)
        self.status_code = status_code


def about(model_id):
    return KNOWN.get(model_id, {})


def whole(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def note(model):
    """Keeps what the list says about one model and returns how the app describes it."""
    model_id = model["id"]
    able = model.get("capabilities") or {}
    room = whole((model.get("sogni") or {}).get("usable_context_length")) or whole(model.get("context_length")) or whole(model.get("max_model_len"))
    KNOWN[model_id] = {
        "context": room,
        "efforts": EFFORTS if able.get("reasoning") else (),
        "vision": able.get("vision", True),  # a model is taken to see unless the list says it cannot
    }

    return ModelInfo(
        id=model_id, provider="sogni", kind="chat", capabilities=capabilities_for("chat", provider_capabilities(model_id)),
        reasoning=KNOWN[model_id]["efforts"], adult=True, context=room,  # any request to Sogni may turn its filter off, so these models may be sent adult content
    )


def provider_capabilities(model_id):
    return frozenset({IMAGE_GENERATION, VISION} if about(model_id).get("vision", True) else {IMAGE_GENERATION})


def as_json(arguments):
    return arguments if isinstance(arguments, str) else json.dumps(arguments)


def from_json(text):
    try:
        found = json.loads(text) if isinstance(text, str) else text
    except json.JSONDecodeError:
        return text

    return found if isinstance(found, dict) else text


def small_enough(image):
    """A picture as Sogni's chat models take it: a PNG no more than 1024 pixels on its longest side."""
    try:
        picture = Image.open(io.BytesIO(base64.b64decode(image)))

        if max(picture.size) <= LONGEST_SIDE and picture.format == "PNG":
            return image

        picture.thumbnail((LONGEST_SIDE, LONGEST_SIDE))
        out = io.BytesIO()
        picture.convert("RGBA" if picture.mode in ("RGBA", "LA", "P") else "RGB").save(out, "PNG")

        return base64.b64encode(out.getvalue()).decode()
    except Exception:
        return image  # not something that can be opened here: it is sent as it is, and Sogni says what is wrong with it


def to_tools(tools):
    return [{"type": "function", "function": {"name": tool.name, "description": tool.description, "parameters": tool.parameters}} for tool in tools]


def sogni_reply(item):
    """True when a saved raw item is a chat-completions assistant message, not a reply block saved by another provider."""
    return isinstance(item, dict) and item.get("role") == "assistant" and "type" not in item


def to_messages(messages, system=None):
    items = [{"role": "system", "content": system}] if system else []

    for message in messages:
        role = message["role"]

        if role == "user" and message.get("images"):
            items.append({"role": "user", "content": [
                {"type": "text", "text": message["content"]},
                *[{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{small_enough(image)}"}} for image in message["images"]],
            ]})
        elif role == "user":
            items.append({"role": "user", "content": message["content"]})
        elif role == "assistant" and message.get("raw") and not message.get(STALE) and all(sogni_reply(item) for item in message["raw"]):
            items.extend(message["raw"])  # its own reply as it was given
        elif role == "assistant":
            calls = [{"id": call.id, "type": "function", "function": {"name": call.name, "arguments": as_json(call.arguments)}} for call in message.get("tool_calls") or []]

            if message.get("content") or calls:
                items.append({"role": "assistant", "content": message.get("content") or "", **({"tool_calls": calls} if calls else {})})
        elif role == "tool":
            items.append({"role": "tool", "tool_call_id": message["tool_call_id"], "content": message["content"] or "(no output)"})

    return items


def count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def usage_of(body):
    usage = body.get("usage") if isinstance(body, dict) else None

    if not isinstance(usage, dict):
        return None

    found = {
        "input": count(usage.get("prompt_tokens")),
        "cached": count((usage.get("prompt_tokens_details") or {}).get("cached_tokens")),
        "output": count(usage.get("completion_tokens")),
    }

    return found if found["input"] or found["output"] else None


def size_for(shape=None):
    """Width and height for a picture of the proportions asked for, such as 16:9, covering the same area whatever the shape."""
    try:
        across, down = (float(part) for part in (shape or "1:1").split(":"))
        wide = math.sqrt(IMAGE_SIDE * IMAGE_SIDE * across / down)
        high = wide * down / across
    except (ValueError, ZeroDivisionError):
        wide = high = IMAGE_SIDE

    return int(round(wide / 16) * 16), int(round(high / 16) * 16)


def links_in(found):
    """Every web address in something Sogni sent back, in the order they appear."""
    if isinstance(found, str):
        return [found] if found.startswith(("http://", "https://")) else []

    if isinstance(found, dict):
        return [link for key in sorted(found, key=lambda key: key != "url") for link in links_in(found[key])]

    if isinstance(found, list):
        return [link for item in found for link in links_in(item)]

    return []


def picture_link(workflow):
    """Where the finished picture is: the first thing the first step made."""
    for step in workflow.get("steps") or []:
        if isinstance(step, dict) and (made := links_in(step.get("artifacts"))):
            return made[0]

    return next(iter(links_in(workflow.get("artifacts"))), None)


def said_of(problem):
    if isinstance(problem, dict):
        return " ".join(str(problem[key]) for key in ("code", "errorCode", "message") if problem.get(key))

    return str(problem) if problem else ""


def why_not(workflow):
    """Why a picture was not made, in a sentence the user can act on."""
    said = " ".join(part for part in [said_of(workflow.get("error")), *(said_of(step.get("error")) for step in workflow.get("steps") or [] if isinstance(step, dict))] if part)

    if not said:  # the reason is sometimes only in the record of what happened
        said = " ".join(str(event.get("message")) for event in workflow.get("events") or [] if isinstance(event, dict) and event.get("message") and "fail" in str(event.get("type") or event.get("event") or ""))

    if CONSENT in said:
        return f"Sogni will not run this image model until its agreement has been accepted. Sign in to Sogni's web app with the same account, choose the model there once and accept the agreement, then try again. ({said})"

    if workflow.get("status") == "waiting_for_user":
        reason = workflow.get("waitingReason")

        return f"Sogni did not make the picture: {WAITING.get(reason, f'it stopped to wait ({reason})')}."

    return f"Sogni did not make the picture: {said or workflow.get('status') or 'no reason was given'}."


def as_png(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data

    out = io.BytesIO()
    Image.open(io.BytesIO(data)).save(out, "PNG")

    return out.getvalue()


class SogniProvider:
    capabilities = frozenset({IMAGE_GENERATION, VISION})
    own_images = True  # an agent on one of these models gets its pictures from Sogni too, unless the owner has chosen an image model

    def __init__(self, model=None):
        self.model = model
        self.capabilities = provider_capabilities(model)
        self.context = about(model).get("context")  # how many tokens the model takes at once, so a run can keep inside it
        self.client = httpx.AsyncClient(base_url=API, timeout=TIMEOUT_SECONDS, headers={"Authorization": f"Bearer {os.getenv('SOGNI_API_KEY') or ''}"})
        self.storage = httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=True)  # where pictures are put and fetched. Its links carry their own permission, so the key is not sent

    async def send(self, method, path, **options):
        response = await self.client.request(method, path, **options)

        try:
            body = response.json() if response.content.strip() else {}
        except ValueError:
            body = {}

        body = body if isinstance(body, dict) else {}
        problem = body.get("error") or (body if body.get("status") == "error" else None)

        if response.status_code >= 400 or problem:
            problem = problem if isinstance(problem, dict) else {"message": problem}
            status = response.status_code if response.status_code >= 400 else 502
            said = problem.get("message") or response.text[:300]

            if problem.get("type") == "api_key_limit_reached":  # the key's own spending limit, which waiting does not lift
                raise ProviderError(402, f"The Sogni API key has reached its {LIMITS.get(str(problem.get('code')), 'spending')} limit: {said}")

            raise ProviderError(status, f"Sogni answered {status}: {said}")

        return body

    async def complete(self, messages, tools, system=None):
        body = {
            "model": self.model, "messages": to_messages(messages, system),
            "sogni_tools": False, "sogni_tool_execution": False,  # only the tools given here, and they are run here
            "safe_content_filter": not content.adult.get(),
        }

        if tools:
            body["tools"] = to_tools(tools)

        level = reasoning.current(about(self.model).get("efforts", EFFORTS))

        if level:
            body["reasoning_effort"] = level

        # Asked for this way Sogni keeps a long answer's connection open, and reports a failure in the answer itself
        answer = await self.send("POST", "/v1/chat/completions", json=body, headers={"X-Sogni-Nonstream-Keepalive": "true"})
        message = ((answer.get("choices") or [{}])[0]).get("message") or {}
        text = THINKING.sub("", message["content"]) if isinstance(message.get("content"), str) else None
        calls = [ToolCall(id=call["id"], name=call["function"]["name"], arguments=from_json(call["function"].get("arguments") or "{}")) for call in message.get("tool_calls") or []]
        kept = {"role": "assistant", "content": text or "", **({"tool_calls": message["tool_calls"]} if calls else {})}

        return ModelReply(message=text or None, tool_calls=calls, raw=[kept] if calls or text else None, usage=usage_of(answer))

    async def list_models(self):
        if not os.getenv("SOGNI_API_KEY"):
            return []  # no key set: Sogni is simply not offered, with no error to log every half minute

        listed = (await self.send("GET", "/v1/models")).get("data") or []
        models = sorted((note(model) for model in listed if isinstance(model, dict) and model.get("id")), key=lambda model: model.id)

        return [*models, ModelInfo(id=self.image_model(), provider="sogni", kind="image")]

    def image_model(self, wanted=None):
        """The image model to use: the one asked for, or this provider's own when none was."""
        return wanted or (os.getenv("SOGNI_IMAGE_MODEL") or "").strip() or IMAGE_MODEL

    async def link_for(self, data, mime):
        """Puts a reference picture where Sogni's image models can read it, and returns its address."""
        where = {"type": "startingImage", "jobId": uuid.uuid4().hex.upper(), "imageId": uuid.uuid4().hex.upper()}
        upload = (await self.send("GET", "/v1/image/uploadUrl", params={**where, "contentType": mime}))["data"]["uploadUrl"]

        (await self.storage.put(upload, content=data, headers={"Content-Type": mime})).raise_for_status()

        return (await self.send("GET", "/v1/image/downloadUrl", params=where))["data"]["downloadUrl"]

    async def make_image(self, prompt, references=(), model=None, shape=None):
        """An image from a description, kept consistent with any reference pictures given as (bytes, mime type).
        shape is the proportions wanted, such as 16:9."""
        model = self.image_model(model)
        wide, high = size_for(shape)
        references = list(references)[:MOST_REFERENCES]
        arguments = {"prompt": prompt, "model": model, "width": wide, "height": high, "numberOfVariations": 1, "outputFormat": "png"}
        body = {"confirm_cost": True, "safe_content_filter": not content.adult.get()}

        if references:
            body["media_references"] = [{"kind": "image", "url": await self.link_for(data, mime)} for data, mime in references]
            arguments["sourceImageIndex"] = -1  # the first picture sent with this request
            arguments["sourceImageIndices"] = [-(place + 2) for place in range(len(references) - 1)]

        body["input"] = {"title": prompt[:80], "steps": [{"id": "image", "toolName": "edit_image" if references else "generate_image", "arguments": arguments}]}
        workflow = (await self.send("POST", "/v1/creative-agent/workflows", json=body))["data"]["workflow"]
        waited = 0

        while workflow.get("status") not in DONE:
            if waited >= IMAGE_WAIT_SECONDS:
                raise RuntimeError(f"Sogni had not finished the picture after {IMAGE_WAIT_SECONDS} seconds.")

            await asyncio.sleep(POLL_SECONDS)
            waited += POLL_SECONDS
            workflow = (await self.send("GET", f"/v1/creative-agent/workflows/{workflow['workflowId']}"))["data"]["workflow"]

        link = picture_link(workflow) if workflow.get("status") in ("completed", "partial_failure") else None

        if not link:
            raise RuntimeError(why_not(workflow))

        made = await self.storage.get(link)
        made.raise_for_status()

        pricing.charge("image", model)

        return as_png(made.content)

    async def generate_image(self, prompt):
        return await self.make_image(prompt)

    async def edit_image(self, png, prompt):
        return await self.make_image(prompt, references=[(png, "image/png")])
