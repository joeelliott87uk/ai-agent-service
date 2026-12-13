import asyncio
import base64
import io
import json

import httpx
import pytest
from PIL import Image

from app.providers import sogni_provider
from app.providers.sogni_provider import API, ProviderError, SogniProvider, size_for
from app.runtime import content, failures, reasoning
from app.runtime.types import ModelReply, Tool, ToolCall


def picture(size=(64, 64), kind="PNG"):
    out = io.BytesIO()
    Image.new("RGB", size, "teal").save(out, kind)

    return out.getvalue()


CHAT = {"id": "open-chat-1", "object": "model", "capabilities": {"reasoning": True}, "context_length": 65536, "sogni": {"usable_context_length": 63488}}
PLAIN = {"id": "plain-chat-1", "object": "model", "capabilities": {}, "context_length": 131072}
LOOK = Tool(name="look_up", description="Looks a word up.", parameters={"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"], "additionalProperties": False}, function=lambda word: word)


class Sogni:
    """Sogni's server, answering from a list of what to say next and noting every request."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def handle(self, request):
        self.requests.append(request)
        found = self.answers.pop(0)

        if isinstance(found, httpx.Response):
            return found

        return httpx.Response(200, json=found)

    def sent(self, index=-1):
        return json.loads(self.requests[index].content)

    def paths(self):
        return [f"{request.method} {request.url.path}" for request in self.requests]


@pytest.fixture
def sogni(monkeypatch):
    monkeypatch.setenv("SOGNI_API_KEY", "key-123")
    monkeypatch.delenv("SOGNI_IMAGE_MODEL", raising=False)
    monkeypatch.setattr(sogni_provider, "KNOWN", {})
    monkeypatch.setattr(sogni_provider, "POLL_SECONDS", 0)

    def make(*answers, model="open-chat-1"):
        server = Sogni(*answers)
        provider = SogniProvider(model)
        provider.client = httpx.AsyncClient(base_url=API, transport=httpx.MockTransport(server.handle), headers=dict(provider.client.headers))
        provider.storage = httpx.AsyncClient(transport=httpx.MockTransport(server.handle))

        return provider, server

    return make


def said(text, calls=()):
    return {"choices": [{"message": {"role": "assistant", "content": text, **({"tool_calls": list(calls)} if calls else {})}}], "usage": {"prompt_tokens": 120, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 100}}}


def workflow(status, **more):
    return {"status": "success", "data": {"workflow": {"workflowId": "wf_9", "status": status, **more}}}


def made(link="https://storage.test/made.png"):
    return workflow("completed", steps=[{"id": "image", "artifacts": [{"url": link}]}])


def test_without_a_key_sogni_is_simply_not_offered(sogni, monkeypatch):
    provider, server = sogni()
    monkeypatch.delenv("SOGNI_API_KEY")

    assert asyncio.run(provider.list_models()) == [] and server.requests == []


def test_the_models_and_how_much_each_takes_come_from_sognis_own_list(sogni):
    provider, server = sogni({"object": "list", "data": [PLAIN, CHAT]})
    models = asyncio.run(provider.list_models())

    assert server.requests[0].headers["Authorization"] == "Bearer key-123" and server.paths() == ["GET /v1/models"]
    assert [(model.id, model.kind, model.context, model.adult) for model in models] == [
        ("open-chat-1", "chat", 63488, True), ("plain-chat-1", "chat", 131072, True), ("seedream-5-0-pro-uncensored", "image", None, False),
    ]
    assert models[0].reasoning == ("minimal", "low", "medium", "high") and models[1].reasoning == ()
    assert {"tool_use", "vision", "image_generation"} <= set(models[0].capabilities) and "web_search" not in models[0].capabilities
    assert SogniProvider("open-chat-1").context == 63488  # a run on this model keeps inside what it takes


def test_another_image_model_can_be_named_in_the_settings_file(sogni, monkeypatch):
    provider, server = sogni({"data": [CHAT]}, workflow("queued"), made(), httpx.Response(200, content=picture()))
    monkeypatch.setenv("SOGNI_IMAGE_MODEL", "seedream-5-5-uncensored")

    assert asyncio.run(provider.list_models())[-1].id == "seedream-5-5-uncensored"

    asyncio.run(provider.make_image("A lighthouse"))

    assert server.sent(1)["input"]["steps"][0]["arguments"]["model"] == "seedream-5-5-uncensored"


def test_a_chat_sends_only_our_tools_and_reads_back_the_calls_and_the_words(sogni):
    asked = [{"id": "call_1", "type": "function", "function": {"name": "look_up", "arguments": '{"word": "tide"}'}}]
    provider, server = sogni(said("<think>They want a word.</think>", asked), said("<think>Now answer.</think>\n\nA tide is the sea rising."))
    history = [{"role": "user", "content": "What is a tide?"}]
    first = asyncio.run(provider.complete(history, [LOOK], system="Be brief."))
    history += [{"role": "assistant", "content": first.message, "tool_calls": first.tool_calls, "raw": first.raw}, {"role": "tool", "tool_call_id": "call_1", "content": "The rise of the sea."}]
    second = asyncio.run(provider.complete(history, [LOOK], system="Be brief."))
    body = server.sent(0)

    assert server.paths() == ["POST /v1/chat/completions"] * 2 and server.requests[0].headers["X-Sogni-Nonstream-Keepalive"] == "true"
    assert (body["model"], body["sogni_tools"], body["sogni_tool_execution"], body["safe_content_filter"]) == ("open-chat-1", False, False, True)
    assert body["tools"] == [{"type": "function", "function": {"name": "look_up", "description": "Looks a word up.", "parameters": LOOK.parameters}}]
    assert body["messages"] == [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "What is a tide?"}] and "reasoning_effort" not in body
    assert first == ModelReply(tool_calls=[ToolCall(id="call_1", name="look_up", arguments={"word": "tide"})], raw=first.raw, usage={"input": 120, "cached": 100, "output": 30})
    assert second.message == "A tide is the sea rising."  # the model's thinking out loud is not part of what it said
    assert server.sent(1)["messages"][2:] == [{"role": "assistant", "content": "", "tool_calls": asked}, {"role": "tool", "tool_call_id": "call_1", "content": "The rise of the sea."}]


def test_the_filter_is_turned_off_only_for_an_adult_agent(sogni):
    provider, server = sogni(said("Yes."), said("Yes."), workflow("queued"), made(), httpx.Response(200, content=picture()))

    async def both():
        await provider.complete([{"role": "user", "content": "hello"}], [])
        content.adult.set(True)
        await provider.complete([{"role": "user", "content": "hello"}], [])
        await provider.make_image("A portrait")

    asyncio.run(both())

    assert [server.sent(index)["safe_content_filter"] for index in (0, 1, 2)] == [True, False, False]


def test_the_reasoning_level_is_sent_when_the_model_offers_it(sogni):
    provider, server = sogni({"data": [CHAT, PLAIN]}, said("ok"), said("ok"))

    async def go():
        await provider.list_models()
        reasoning.chosen.set("high")
        await provider.complete([{"role": "user", "content": "hi"}], [])
        plain = SogniProvider("plain-chat-1")
        plain.client = provider.client
        await plain.complete([{"role": "user", "content": "hi"}], [])

    asyncio.run(go())

    assert server.sent(1)["reasoning_effort"] == "high" and "reasoning_effort" not in server.sent(2)


def test_a_picture_is_scaled_to_what_the_chat_models_take(sogni):
    provider, server = sogni(said("A teal square."))
    big = base64.b64encode(picture((3000, 1500), "JPEG")).decode()
    asyncio.run(provider.complete([{"role": "user", "content": "What is this?", "images": [big]}], []))
    part = server.sent()["messages"][0]["content"][1]
    shown = Image.open(io.BytesIO(base64.b64decode(part["image_url"]["url"].removeprefix("data:image/png;base64,"))))

    assert part["type"] == "image_url" and (shown.format, shown.size) == ("PNG", (1024, 512))


@pytest.mark.parametrize("answer, status, words, kind, retry", [
    (httpx.Response(400, json={"error": {"message": "'messages' is required", "type": "invalid_request_error", "code": "invalid_request_error"}}), 400, "'messages' is required", "unknown", False),
    (httpx.Response(429, json={"error": {"message": "Daily limit reached", "type": "api_key_limit_reached", "code": "4202"}}), 402, "daily limit", "credits", False),
    (httpx.Response(429, json={"error": {"message": "Slow down", "type": "rate_limit_error"}}), 429, "Slow down", "rate_limit", True),
    (httpx.Response(200, content=b"   \n " + json.dumps({"error": {"message": "The worker went away"}}).encode()), 502, "The worker went away", "unavailable", True),
    (httpx.Response(524, text="error code: 524"), 524, "error code: 524", "unavailable", True),
    (httpx.Response(403, text="error code: 1010"), 403, "error code: 1010", "auth", False),
    (httpx.Response(400, json={"status": "error", "errorCode": 102, "message": "Creative workflow requires input.steps"}), 400, "requires input.steps", "unknown", False),
])
def test_a_refusal_says_what_sogni_said_and_whether_waiting_will_help(sogni, answer, status, words, kind, retry):
    provider, server = sogni(answer)

    with pytest.raises(ProviderError) as refused:
        asyncio.run(provider.complete([{"role": "user", "content": "hi"}], []))

    failure = failures.classify_failure(refused.value)

    assert refused.value.status_code == status and words in str(refused.value)
    assert (failure.kind, failure.retry) == (kind, retry)


def test_a_long_answer_that_arrives_after_keepalive_spaces_is_read(sogni):
    provider, server = sogni(httpx.Response(200, content=b" " * 40 + json.dumps(said("Here at last.")).encode()))

    assert asyncio.run(provider.complete([{"role": "user", "content": "hi"}], [])).message == "Here at last."


def test_a_picture_is_asked_for_waited_for_and_fetched(sogni):
    provider, server = sogni(workflow("queued"), workflow("running"), made("https://storage.test/out/made.jpg?sig=abc"), httpx.Response(200, content=picture(kind="JPEG")))
    png = asyncio.run(provider.make_image("A harbour at dusk", shape="16:9"))
    body = server.sent(0)

    assert server.paths() == ["POST /v1/creative-agent/workflows", "GET /v1/creative-agent/workflows/wf_9", "GET /v1/creative-agent/workflows/wf_9", "GET /out/made.jpg"]
    assert body == {
        "confirm_cost": True, "safe_content_filter": True,
        "input": {"title": "A harbour at dusk", "steps": [{"id": "image", "toolName": "generate_image", "arguments": {
            "prompt": "A harbour at dusk", "model": "seedream-5-0-pro-uncensored", "width": 2048, "height": 1152, "numberOfVariations": 1, "outputFormat": "png",
        }}]},
    }
    assert "Authorization" not in server.requests[-1].headers and str(server.requests[-1].url).endswith("?sig=abc")  # the link is used as given, and the key stays with Sogni
    assert Image.open(io.BytesIO(png)).format == "PNG"  # whatever came back, the app is handed a PNG


def test_reference_pictures_are_put_where_the_image_model_can_read_them(sogni):
    def place(name):
        return [
            {"status": "success", "data": {"uploadUrl": f"https://storage.test/in/{name}?sig=up"}}, httpx.Response(200),
            {"status": "success", "data": {"downloadUrl": f"https://storage.test/in/{name}?sig=down"}},
        ]

    provider, server = sogni(*place("one"), *place("two"), workflow("queued"), made(), httpx.Response(200, content=picture()))
    asyncio.run(provider.make_image("The same woman, now in a red coat", references=[(b"first", "image/png"), (b"second", "image/jpeg")]))
    asked, body = server.requests[0].url.params, server.sent(6)

    assert server.paths()[:6] == ["GET /v1/image/uploadUrl", "PUT /in/one", "GET /v1/image/downloadUrl"] + ["GET /v1/image/uploadUrl", "PUT /in/two", "GET /v1/image/downloadUrl"]
    assert asked["type"] == "startingImage" and asked["contentType"] == "image/png" and asked["jobId"] and asked["imageId"]
    assert dict(server.requests[2].url.params) == {key: asked[key] for key in ("type", "jobId", "imageId")}  # the same picture is asked back for
    assert (server.requests[1].content, server.requests[1].headers["Content-Type"]) == (b"first", "image/png") and server.requests[4].content == b"second"
    assert body["media_references"] == [{"kind": "image", "url": "https://storage.test/in/one?sig=down"}, {"kind": "image", "url": "https://storage.test/in/two?sig=down"}]
    assert body["input"]["steps"][0]["toolName"] == "edit_image"
    assert (body["input"]["steps"][0]["arguments"]["sourceImageIndex"], body["input"]["steps"][0]["arguments"]["sourceImageIndices"]) == (-1, [-2])


@pytest.mark.parametrize("ended, words", [
    (workflow("failed", error={"code": 4103, "message": "Model consent required"}), "its agreement has been accepted"),
    (workflow("failed", steps=[{"id": "image", "error": "The prompt was refused"}]), "Sogni did not make the picture: The prompt was refused."),
    (workflow("waiting_for_user", waitingReason="insufficient_credit"), "does not have enough credit"),
    (workflow("cancelled"), "Sogni did not make the picture: cancelled."),
    (workflow("completed", steps=[{"id": "image", "artifacts": []}]), "Sogni did not make the picture: completed."),
])
def test_a_picture_that_was_not_made_says_why(sogni, ended, words):
    provider, server = sogni(workflow("queued"), ended)

    with pytest.raises(RuntimeError, match=words):
        asyncio.run(provider.make_image("A harbour"))


def test_a_picture_that_never_finishes_is_given_up_on(sogni, monkeypatch):
    monkeypatch.setattr(sogni_provider, "IMAGE_WAIT_SECONDS", 0)
    provider, server = sogni(workflow("queued"))

    with pytest.raises(RuntimeError, match="had not finished the picture"):
        asyncio.run(provider.make_image("A harbour"))


@pytest.mark.parametrize("shape, size", [(None, (1536, 1536)), ("1:1", (1536, 1536)), ("16:9", (2048, 1152)), ("9:16", (1152, 2048)), ("3:2", (1888, 1248)), ("2:3", (1248, 1888)), ("odd", (1536, 1536))])
def test_every_shape_covers_the_same_area_at_a_size_sogni_takes(shape, size):
    wide, high = size_for(shape)

    assert (wide, high) == size and 921_600 <= wide * high <= 2_610_000
