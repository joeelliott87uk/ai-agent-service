import pytest
from fastapi.testclient import TestClient

from app.media import headshots
from app.persistence.database import get_session
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime.types import ModelInfo
from main import app

CHAT = ModelInfo(id="fake-chat", provider="fake", kind="chat")
IMAGE = ModelInfo(id="fake-image", provider="fake", kind="image")
MISSING_ID = "00000000-0000-0000-0000-000000000000"


@pytest.fixture
def client(session, monkeypatch, fake_images):
    monkeypatch.setattr(
        registry,
        "PROVIDERS",
        {"fake": lambda: FakeProvider([], models=[CHAT, IMAGE])},
    )
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()
    registry.clear_cache()


def agent_body(**changes):
    body = {
        "name": "Atlas",
        "description": "Research helper",
        "gender": "female",
        "model_id": "fake-chat",
        "system_prompt": "Be precise.",
        "headshot": "/media/headshots/existing.png",
    }
    body.update(changes)
    return body


def test_create_then_list_agents(client):
    created = client.post("/agents", json=agent_body())

    assert created.status_code == 201
    assert created.json()["name"] == "Atlas"
    assert [agent["name"] for agent in client.get("/agents").json()] == ["Atlas"]


def test_get_one_agent(client):
    agent_id = client.post("/agents", json=agent_body()).json()["id"]

    response = client.get(f"/agents/{agent_id}")

    assert response.status_code == 200
    assert response.json()["model_id"] == "fake-chat"


def test_missing_agent_is_404(client):
    response = client.get(f"/agents/{MISSING_ID}")

    assert response.status_code == 404


def test_update_agent(client):
    agent_id = client.post("/agents", json=agent_body()).json()["id"]

    response = client.put(f"/agents/{agent_id}", json=agent_body(name="Atlas Two", description="Updated"))

    assert response.status_code == 200
    assert response.json()["name"] == "Atlas Two"
    assert client.get(f"/agents/{agent_id}").json()["description"] == "Updated"


def test_update_missing_agent_is_404(client):
    response = client.put(f"/agents/{MISSING_ID}", json=agent_body())

    assert response.status_code == 404


def test_update_with_bad_model_leaves_agent_unchanged(client):
    agent_id = client.post("/agents", json=agent_body()).json()["id"]

    response = client.put(f"/agents/{agent_id}", json=agent_body(name="Changed", model_id="nope"))

    assert response.status_code == 422
    assert client.get(f"/agents/{agent_id}").json()["name"] == "Atlas"


def test_delete_agent(client):
    agent_id = client.post("/agents", json=agent_body()).json()["id"]

    assert client.delete(f"/agents/{agent_id}").status_code == 204
    assert client.get(f"/agents/{agent_id}").status_code == 404
    assert client.get("/agents").json() == []


def test_unknown_model_is_rejected(client):
    response = client.post("/agents", json=agent_body(model_id="nope"))

    assert response.status_code == 422
    assert client.get("/agents").json() == []


def test_non_chat_model_is_rejected(client):
    response = client.post("/agents", json=agent_body(model_id="fake-image"))

    assert response.status_code == 422


def test_empty_name_is_rejected(client):
    response = client.post("/agents", json=agent_body(name=""))

    assert response.status_code == 422


def test_agent_without_a_headshot_gets_a_random_one(client, fake_images):
    created = client.post("/agents", json=agent_body(headshot=""))

    assert created.json()["headshot"].startswith("/media/headshots/")
    assert "woman" in fake_images[0]


def test_agent_with_a_headshot_does_not_generate_one(client, fake_images):
    created = client.post("/agents", json=agent_body(headshot="/media/headshots/mine.png"))

    assert created.json()["headshot"] == "/media/headshots/mine.png"
    assert fake_images == []


def test_agent_is_still_created_if_headshot_generation_fails(client, monkeypatch):
    async def broken(prompt):
        raise RuntimeError("image service down")

    monkeypatch.setattr(headshots, "generate_image", broken)

    response = client.post("/agents", json=agent_body(headshot=""))

    assert response.status_code == 201
    assert response.json()["headshot"] == ""


def test_deleting_an_agent_removes_its_headshot_file(client, tmp_path):
    created = client.post("/agents", json=agent_body(headshot="")).json()
    headshot_file = tmp_path / created["headshot"].split("/")[-1]

    assert headshot_file.exists()

    client.delete(f"/agents/{created['id']}")

    assert not headshot_file.exists()