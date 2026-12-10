import base64
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api import chat as chat_api
from app.api.chat import MAX_HISTORY_CHARS, MAX_HISTORY_MESSAGES, recent_history, title_for
from app.media import headshots
from app.persistence.database import get_session
from app.persistence.models import Agent, Conversation, Message
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime.loop import AgentResult
from app.runtime.types import ModelInfo, ModelReply
from main import app

MISSING_ID = "00000000-0000-0000-0000-000000000000"
PNG = b"fake-png-bytes"


@pytest.fixture
def provider(session, monkeypatch):
    fake = FakeProvider(
        [ModelReply(message=f"answer {n}") for n in range(1, 6)],
        models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")],
    )
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def save_agent(session, name="Atlas"):
    agent = Agent(
        name=name, description="", gender="female", model_id="fake-chat",
        voice_id=None, headshot="", system_prompt="Be precise.",
    )
    session.add(agent)
    session.commit()
    return agent


def say(agent, text, conversation_id=None):
    body = {"message": text, "agent_id": str(agent.id)}
    if conversation_id:
        body["conversation_id"] = conversation_id

    return TestClient(app).post("/chat", json=body)


def stored(role, content):
    return Message(role=role, content=content)


def test_the_first_message_starts_a_conversation_titled_from_it(provider, session):
    agent = save_agent(session)

    response = say(agent, "Help me   plan\nmy week")

    conversation = session.get(Conversation, uuid.UUID(response.json()["conversation_id"]))
    assert conversation.title == "Help me plan my week"
    assert [(m.role, m.content) for m in conversation.messages] == [
        ("user", "Help me   plan\nmy week"),
        ("assistant", "answer 1"),
    ]


def test_a_follow_up_continues_the_same_conversation_with_its_stored_history(provider, session):
    agent = save_agent(session)
    first = say(agent, "hello").json()

    second = say(agent, "and again", first["conversation_id"]).json()

    assert second["conversation_id"] == first["conversation_id"]
    assert provider.calls[1] == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "answer 1"},
        {"role": "user", "content": "and again"},
    ]
    assert len(session.get(Conversation, uuid.UUID(first["conversation_id"])).messages) == 4


def test_the_browser_cannot_supply_history_for_an_agent_chat(provider, session):
    agent = save_agent(session)
    body = {"message": "hi", "agent_id": str(agent.id), "history": [{"role": "user", "content": "x"}]}

    response = TestClient(app).post("/chat", json=body)

    assert response.status_code == 422
    assert provider.calls == []


def test_another_agents_conversation_cannot_be_continued(provider, session):
    atlas, miles = save_agent(session, "Atlas"), save_agent(session, "Miles")
    conversation_id = say(atlas, "hello").json()["conversation_id"]

    assert say(miles, "hi", conversation_id).status_code == 404
    assert say(atlas, "hi", MISSING_ID).status_code == 404


def test_a_failed_reply_saves_nothing(provider, session):
    agent = save_agent(session)
    provider.replies = []

    response = TestClient(app, raise_server_exceptions=False).post(
        "/chat", json={"message": "hello", "agent_id": str(agent.id)}
    )

    assert response.status_code == 500
    assert session.query(Conversation).count() == 0


def test_a_generated_image_is_kept_as_a_file_and_returned_as_a_link(provider, session, tmp_path, monkeypatch):
    monkeypatch.setattr(headshots, "CHAT_IMAGE_DIR", tmp_path)

    async def drawing(*args, **kwargs):
        return AgentResult(text="Here you go", image=base64.b64encode(PNG).decode())

    monkeypatch.setattr(chat_api, "run_agent", drawing)
    agent = save_agent(session)

    data = say(agent, "draw a cat").json()

    assert data["image"].startswith("/media/chat/")
    assert (tmp_path / data["image"].removeprefix("/media/chat/")).read_bytes() == PNG
    stored_messages = session.get(Conversation, uuid.UUID(data["conversation_id"])).messages
    assert stored_messages[1].image == data["image"]


def test_conversations_are_listed_newest_first_for_their_own_agent(provider, session):
    agent, other = save_agent(session), save_agent(session, "Miles")
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)

    for days, title, owner in [(0, "oldest", agent), (2, "newest", agent), (1, "middle", agent), (3, "not mine", other)]:
        session.add(Conversation(agent_id=owner.id, title=title, updated_at=base + timedelta(days=days)))
    session.commit()

    response = TestClient(app).get(f"/agents/{agent.id}/conversations")

    assert [item["title"] for item in response.json()] == ["newest", "middle", "oldest"]
    assert TestClient(app).get(f"/agents/{MISSING_ID}/conversations").status_code == 404


def test_a_conversation_can_be_reopened_in_full(provider, session):
    agent = save_agent(session)
    conversation_id = say(agent, "hello").json()["conversation_id"]

    data = TestClient(app).get(f"/conversations/{conversation_id}").json()

    assert data["title"] == "hello"
    assert all(message["created_at"] and message["feedback"] is None for message in data["messages"])
    assert [{key: message[key] for key in ("role", "content", "image", "images")} for message in data["messages"]] == [
        {"role": "user", "content": "hello", "image": None, "images": []},
        {"role": "assistant", "content": "answer 1", "image": None, "images": []},
    ]
    assert TestClient(app).get(f"/conversations/{MISSING_ID}").status_code == 404


def test_deleting_a_conversation_removes_its_messages_and_images(provider, session, tmp_path, monkeypatch):
    monkeypatch.setattr(headshots, "CHAT_IMAGE_DIR", tmp_path)
    (tmp_path / "pic.png").write_bytes(PNG)
    agent = save_agent(session)
    conversation = Conversation(agent_id=agent.id, title="t", messages=[stored("user", "hi"), Message(role="assistant", content="", image="/media/chat/pic.png")])
    session.add(conversation)
    session.commit()

    response = TestClient(app).delete(f"/conversations/{conversation.id}")

    assert response.status_code == 204
    assert session.query(Conversation).count() == 0
    assert session.query(Message).count() == 0
    assert not (tmp_path / "pic.png").exists()


def test_deleting_an_agent_removes_its_conversations_and_images(provider, session, tmp_path, monkeypatch):
    monkeypatch.setattr(headshots, "CHAT_IMAGE_DIR", tmp_path)
    (tmp_path / "pic.png").write_bytes(PNG)
    agent = save_agent(session)
    session.add(Conversation(agent_id=agent.id, title="t", messages=[Message(role="assistant", content="", image="/media/chat/pic.png")]))
    session.commit()

    assert TestClient(app).delete(f"/agents/{agent.id}").status_code == 204

    assert session.query(Conversation).count() == 0
    assert session.query(Message).count() == 0
    assert not (tmp_path / "pic.png").exists()


def test_history_stops_at_the_character_budget_and_keeps_the_newest():
    messages = [stored("user" if n % 2 == 0 else "assistant", f"{n}:" + "x" * 4_000) for n in range(20)]

    history = recent_history(messages)

    assert len("".join(m["content"] for m in history)) <= MAX_HISTORY_CHARS
    assert history[-1]["content"].startswith("19:")
    assert 0 < len(history) < 20


def test_history_is_also_capped_by_message_count():
    messages = [stored("user" if n % 2 == 0 else "assistant", "hi") for n in range(MAX_HISTORY_MESSAGES + 50)]

    assert len(recent_history(messages)) <= MAX_HISTORY_MESSAGES


def test_history_never_starts_with_an_assistant_message_and_skips_empty_ones():
    messages = [stored("assistant", "stray"), stored("user", "q1"), stored("assistant", ""), stored("assistant", "a1")]

    assert recent_history(messages) == [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
    ]


def test_a_short_chat_is_sent_whole():
    messages = [stored("user", "q"), stored("assistant", "a")]

    assert recent_history(messages) == [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}]


def test_long_titles_are_shortened():
    assert title_for("short") == "short"
    assert len(title_for("word " * 40)) <= 60
    assert title_for("word " * 40).endswith("…")