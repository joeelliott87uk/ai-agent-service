import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import agents
from app.runtime.types import ModelInfo, ModelReply
from main import app

MISSING_ID = "00000000-0000-0000-0000-000000000000"


def test_chat_endpoint_runs_the_loop(monkeypatch):
    fake = FakeProvider([ModelReply(message="Hello from the fake")])
    monkeypatch.setattr(agents, "default_provider", lambda: fake)

    response = TestClient(app).post("/chat", json={"message": "hi"})

    assert response.status_code == 200
    assert response.json()["response"] == "Hello from the fake"


@pytest.fixture
def fake_agent_provider(session, monkeypatch):
    fake = FakeProvider(
        [ModelReply(message="Hello from Atlas")],
        models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")],
    )
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def save_agent(session, model_id="fake-chat"):
    agent = Agent(
        name="Atlas",
        description="",
        gender="female",
        model_id=model_id,
        voice_id=None,
        headshot="",
        system_prompt="Be precise.",
    )
    session.add(agent)
    session.commit()
    return agent


def test_chat_with_an_agent_uses_its_model_and_system_prompt(fake_agent_provider, session):
    agent = save_agent(session)

    response = TestClient(app).post("/chat", json={"message": "hi", "agent_id": str(agent.id)})

    assert response.status_code == 200
    assert response.json()["response"] == "Hello from Atlas"
    assert fake_agent_provider.systems == ["Be precise."]


def test_chat_with_an_unknown_agent_is_404(fake_agent_provider):
    response = TestClient(app).post("/chat", json={"message": "hi", "agent_id": MISSING_ID})

    assert response.status_code == 404


def test_chat_with_an_agent_whose_model_is_gone_is_422(fake_agent_provider, session):
    agent = save_agent(session, model_id="gone-model")

    response = TestClient(app).post("/chat", json={"message": "hi", "agent_id": str(agent.id)})

    assert response.status_code == 422