import asyncio
import base64
import io
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.api import chat as chat_api
from app.media import headshots
from app.media.images import MAX_EDGE, MAX_IMAGES, MAX_IMAGE_BYTES, prepare_image
from app.persistence.database import get_session
from app.persistence.models import Agent, Attachment, Conversation, Message
from app.providers import google_genai_provider, openai_provider, registry
from app.providers.fake_provider import FakeProvider
from app.runtime.agents import run_agent
from app.runtime.capabilities import VISION
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from app.tools.image_tools import SELF_PORTRAIT, generate_image_tool
from main import app


def picture(size=(40, 30), fmt="PNG", mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, size, "red").save(out, fmt)
    return base64.b64encode(out.getvalue()).decode()


def decoded(encoded):
    return Image.open(io.BytesIO(base64.b64decode(encoded)))


def test_a_small_picture_comes_back_as_a_png():
    image = decoded(prepare_image(picture(fmt="JPEG")))

    assert (image.format, image.size) == ("PNG", (40, 30))


def test_a_large_picture_is_scaled_down_and_keeps_its_shape():
    image = decoded(prepare_image(picture(size=(3200, 2000))))

    assert image.size == (MAX_EDGE, MAX_EDGE * 2000 // 3200)


def test_transparency_is_kept():
    image = decoded(prepare_image(picture(mode="RGBA")))

    assert image.mode == "RGBA"


@pytest.mark.parametrize("encoded", [
    pytest.param("not base64 !!", id="not base64"),
    pytest.param(base64.b64encode(b"just some text").decode(), id="not an image"),
    pytest.param(picture(fmt="BMP"), id="unsupported format"),
    pytest.param(base64.b64encode(b"x" * (MAX_IMAGE_BYTES + 1)).decode(), id="too big"),
])
def test_things_that_are_not_usable_pictures_are_refused(encoded):
    with pytest.raises(ValueError):
        prepare_image(encoded)


@pytest.fixture
def seeing(session, monkeypatch, tmp_path):
    fake = FakeProvider(
        [ModelReply(message=f"answer {n}") for n in range(1, 5)],
        models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")],
    )
    fake.capabilities = frozenset({VISION})
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    monkeypatch.setattr(headshots, "CHAT_IMAGE_DIR", tmp_path)
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def save_agent(session):
    agent = Agent(
        name="Atlas", description="", gender="female", model_id="fake-chat",
        voice_id=None, headshot="", system_prompt="Be precise.",
    )
    session.add(agent)
    session.commit()
    return agent


def say(agent, text, images=(), conversation_id=None):
    body = {"message": text, "agent_id": str(agent.id), "images": list(images)}
    if conversation_id:
        body["conversation_id"] = conversation_id

    return TestClient(app).post("/chat", json=body)


def test_the_model_is_shown_the_pictures_with_the_message(seeing, session):
    agent = save_agent(session)

    response = say(agent, "what is this?", [picture(), picture(fmt="JPEG")])

    assert response.status_code == 200
    sent = seeing.calls[0][-1]
    assert sent["content"] == "what is this?"
    assert [decoded(image).format for image in sent["images"]] == ["PNG", "PNG"]


def test_pictures_are_saved_with_the_message_and_come_back_when_the_chat_is_reopened(seeing, session, tmp_path):
    agent = save_agent(session)

    conversation_id = say(agent, "look", [picture()]).json()["conversation_id"]

    saved = TestClient(app).get(f"/conversations/{conversation_id}").json()["messages"]
    assert len(saved[0]["images"]) == 1
    assert saved[0]["images"][0].startswith("/media/chat/")
    assert (tmp_path / saved[0]["images"][0].removeprefix("/media/chat/")).is_file()
    assert saved[1]["images"] == []


def test_only_the_current_message_carries_pictures_so_old_ones_are_not_paid_for_again(seeing, session):
    agent = save_agent(session)
    conversation_id = say(agent, "look", [picture()]).json()["conversation_id"]

    say(agent, "and now?", conversation_id=conversation_id)

    assert all("images" not in message for message in seeing.calls[1])


def test_a_picture_with_no_words_is_given_a_default_message(seeing, session):
    agent = save_agent(session)

    conversation_id = say(agent, "", [picture()]).json()["conversation_id"]

    assert seeing.calls[0][-1]["content"] == chat_api.IMAGE_ONLY_MESSAGE
    conversation = session.get(Conversation, uuid.UUID(conversation_id))
    assert conversation.messages[0].content == chat_api.IMAGE_ONLY_MESSAGE
    assert conversation.title == chat_api.IMAGE_ONLY_MESSAGE


def test_a_model_that_cannot_see_is_told_what_the_users_picture_shows(seeing, session, monkeypatch):
    class Eyes:
        """Another model on the account, which can see."""

        async def list_models(self):
            return [ModelInfo(id="eyes", provider="other", kind="chat", capabilities=("tool_use", VISION))]

        async def complete(self, messages, tools, system=None):
            return ModelReply(message=f"1. A red square. ({len(messages[-1]['images'])} picture)")

    def other(model_id=None):
        return Eyes()

    other.complete = True
    seeing.capabilities = frozenset()
    seeing.models = [ModelInfo(id="fake-chat", provider="fake", kind="chat", capabilities=("tool_use",))]
    monkeypatch.setattr(registry, "PROVIDERS", {**registry.PROVIDERS, "other": other})
    registry.clear_cache()
    agent = save_agent(session)

    response = say(agent, "look", [picture()])
    sent = seeing.calls[0][-1]

    assert response.status_code == 200 and "images" not in sent  # no picture goes to a model that cannot take one
    assert sent["content"].startswith("look\n\nYou cannot see pictures on this model, so another model looked for you.") and "A red square. (1 picture)" in sent["content"]

    saved = session.query(Conversation).one().messages[0]

    assert saved.content == "look" and len(saved.attachments) == 1  # the user's own message is kept as they wrote it, with their picture


def test_with_no_model_that_can_see_the_agent_is_told_so_plainly(seeing, session):
    seeing.capabilities = frozenset()
    seeing.models = [ModelInfo(id="fake-chat", provider="fake", kind="chat", capabilities=("tool_use",))]
    registry.clear_cache()

    response = say(save_agent(session), "look", [picture()])

    assert response.status_code == 200 and "no other model on this account can describe them" in seeing.calls[0][-1]["content"]


def test_bad_pictures_are_refused(seeing, session):
    agent = save_agent(session)

    assert say(agent, "look", ["not base64 !!"]).status_code == 422
    assert say(agent, "look", [picture()] * (MAX_IMAGES + 1)).status_code == 422
    assert say(agent, "", []).status_code == 422
    assert seeing.calls == []


def test_a_chat_without_an_agent_does_not_take_pictures():
    response = TestClient(app).post("/chat", json={"message": "hi", "images": [picture()]})

    assert response.status_code == 422


def test_deleting_a_chat_removes_its_pictures_from_disk(seeing, session, tmp_path):
    agent = save_agent(session)
    conversation_id = say(agent, "look", [picture()]).json()["conversation_id"]
    assert len(list(tmp_path.iterdir())) == 1

    assert TestClient(app).delete(f"/conversations/{conversation_id}").status_code == 204

    assert list(tmp_path.iterdir()) == []
    assert session.query(Attachment).count() == 0


def test_deleting_an_agent_removes_its_pictures_from_disk(seeing, session, tmp_path):
    agent = save_agent(session)
    say(agent, "look", [picture()])

    assert TestClient(app).delete(f"/agents/{agent.id}").status_code == 204

    assert list(tmp_path.iterdir()) == []
    assert session.query(Message).count() == 0


# The identity pack: an agent drawing itself from its own headshot

PORTRAIT_BYTES = b"portrait-png"
PORTRAIT = base64.b64encode(PORTRAIT_BYTES).decode()
DRAW_SELF = ModelReply(tool_calls=[
    ToolCall(id="1", name="generate_image", arguments={"prompt": "at a desk", "use_my_headshot": True}),
])
DRAW_OTHER = ModelReply(tool_calls=[
    ToolCall(id="1", name="generate_image", arguments={"prompt": "a cat", "use_my_headshot": False}),
])


class Drawer(FakeProvider):
    capabilities = frozenset({"image_generation"})

    def __init__(self, replies):
        super().__init__(replies)
        self.drawn = []
        self.edited = []

    async def generate_image(self, prompt):
        self.drawn.append(prompt)
        return b"fresh"

    async def edit_image(self, png, prompt):
        self.edited.append((png, prompt))
        return b"edited"


def test_an_agent_with_a_headshot_can_ask_for_a_picture_of_itself():
    provider = Drawer([DRAW_SELF, ModelReply(message="done")])

    result = asyncio.run(run_agent("draw yourself at a desk", provider=provider, portrait=PORTRAIT))

    assert provider.edited == [(PORTRAIT_BYTES, SELF_PORTRAIT + "at a desk")]
    assert provider.drawn == []
    assert base64.b64decode(result.image) == b"edited"


def test_other_pictures_are_drawn_from_scratch_as_before():
    provider = Drawer([DRAW_OTHER, ModelReply(message="done")])

    asyncio.run(run_agent("draw a cat", provider=provider, portrait=PORTRAIT))

    assert provider.drawn == ["a cat"]
    assert provider.edited == []


def test_the_extra_option_exists_only_when_a_self_portrait_is_possible():
    with_pack = generate_image_tool(lambda prompt: None, lambda png, prompt: None, PORTRAIT)
    no_headshot = generate_image_tool(lambda prompt: None, lambda png, prompt: None, None)
    no_editing = generate_image_tool(lambda prompt: None, None, PORTRAIT)

    assert with_pack.parameters["required"] == ["prompt", "use_my_headshot"]
    assert with_pack.parameters["properties"]["use_my_headshot"]["type"] == "boolean"
    assert no_headshot.parameters["required"] == ["prompt"]
    assert no_editing.parameters["required"] == ["prompt"]


def test_a_provider_that_cannot_edit_images_just_draws_a_new_picture():
    class NoEditing(Drawer):
        edit_image = None

    provider = NoEditing([ModelReply(tool_calls=[
        ToolCall(id="1", name="generate_image", arguments={"prompt": "at a desk"}),
    ]), ModelReply(message="done")])

    asyncio.run(run_agent("draw yourself", provider=provider, portrait=PORTRAIT))

    assert provider.drawn == ["at a desk"]


def test_the_chat_gives_the_agent_its_own_headshot(seeing, session, monkeypatch):
    seen = {}

    async def spy(*args, **kwargs):
        seen["portrait"] = args[7]
        return SimpleNamespace(text="ok", image=None, steps=[])

    monkeypatch.setattr(chat_api, "run_agent", spy)
    monkeypatch.setattr(chat_api, "load_portrait", lambda url: PORTRAIT)
    agent = save_agent(session)

    say(agent, "hello")

    assert seen["portrait"] == PORTRAIT


class RecordingImages:
    def __init__(self):
        self.sent = None

    async def edit(self, **kwargs):
        self.sent = kwargs
        return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(b"edited").decode())])


def test_openai_edits_an_image_from_the_headshot(monkeypatch):
    images = RecordingImages()
    monkeypatch.setattr(openai_provider, "AsyncOpenAI", lambda: SimpleNamespace(images=images))

    result = asyncio.run(openai_provider.OpenAIProvider("gpt-6-luna").edit_image(PORTRAIT_BYTES, "at a desk"))

    assert result == b"edited"
    assert images.sent["image"] == ("headshot.png", PORTRAIT_BYTES, "image/png")
    assert images.sent["prompt"] == "at a desk"
    assert images.sent["model"] == openai_provider.IMAGE_MODEL


def test_gemini_edits_an_image_from_the_headshot(monkeypatch):
    sent = {}

    async def generate_content(**kwargs):
        sent.update(kwargs)
        part = SimpleNamespace(inline_data=SimpleNamespace(data=b"edited"))
        return SimpleNamespace(parts=[part])

    client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    monkeypatch.setattr(google_genai_provider.genai, "Client", lambda: client)

    result = asyncio.run(google_genai_provider.GoogleProvider().edit_image(PORTRAIT_BYTES, "at a desk"))

    assert result == b"edited"
    picture_part, prompt = sent["contents"]
    assert picture_part.inline_data.data == PORTRAIT_BYTES
    assert picture_part.inline_data.mime_type == "image/png"
    assert prompt == "at a desk"
