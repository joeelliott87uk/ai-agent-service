from fastapi.testclient import TestClient

from app.providers.fake_provider import FakeProvider
from app.runtime import agents
from app.runtime.types import ModelReply
from main import app


def test_chat_endpoint_runs_the_loop(monkeypatch):
    fake = FakeProvider([ModelReply(message="Hello from the fake")])
    monkeypatch.setattr(agents, "default_provider", lambda: fake)

    response = TestClient(app).post("/chat", json={"message": "hi"})

    assert response.status_code == 200
    assert response.json()["response"] == "Hello from the fake"