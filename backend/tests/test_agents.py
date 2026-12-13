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


def test_a_new_agent_gets_every_tool_by_default(client):
    created = client.post("/agents", json=agent_body()).json()

    assert created["tools"] == ["read_file", "write_file", "web_fetch", "web_search", "generate_image", "remember", "recall", "github_read", "github_issues", "open_pull_request", "screenshot", "run_command"]


def test_an_agent_can_be_limited_to_some_tools(client):
    created = client.post("/agents", json=agent_body(tools=["read_file"])).json()

    assert created["tools"] == ["read_file"]
    assert client.get(f"/agents/{created['id']}").json()["tools"] == ["read_file"]


def test_an_agent_can_have_no_tools(client):
    created = client.post("/agents", json=agent_body(tools=[])).json()

    assert created["tools"] == []


def test_an_unknown_tool_is_rejected(client):
    response = client.post("/agents", json=agent_body(tools=["read_file", "delete_everything"]))

    assert response.status_code == 422
    assert "Unknown tool: delete_everything" in str(response.json())


def test_duplicate_tools_are_collapsed(client):
    created = client.post("/agents", json=agent_body(tools=["read_file", "read_file"])).json()

    assert created["tools"] == ["read_file"]


def test_updating_an_agent_changes_its_tools(client):
    agent_id = client.post("/agents", json=agent_body()).json()["id"]

    response = client.put(f"/agents/{agent_id}", json=agent_body(tools=["generate_image"]))

    assert response.json()["tools"] == ["generate_image"]


def test_the_tools_endpoint_lists_what_an_agent_can_be_given(client):
    response = client.get("/tools")

    assert [(tool["name"], tool["requires"]) for tool in response.json()] == [
        ("read_file", "tool_use"),
        ("write_file", "tool_use"),
        ("web_fetch", "tool_use"),
        ("web_search", "tool_use"),  # every tool is offered on every model: what a model cannot do itself is done for it
        ("generate_image", "tool_use"),
        ("remember", "tool_use"),
        ("recall", "tool_use"),
        ("github_read", "tool_use"),
        ("github_issues", "tool_use"),
        ("open_pull_request", "tool_use"),
        ("screenshot", "tool_use"),
        ("run_command", "tool_use"),
    ]


def test_an_agent_working_alone_is_told_how_to_deliver_and_check_its_work():
    from app.runtime.agents import with_autonomy

    own, theirs = with_autonomy("You are Mac.", True), with_autonomy("You are Mac.", True, in_their_folder=True)

    for told in (own, theirs):
        assert "{handover}" not in told
        assert "must open correctly when its HTML file is double-clicked" in told and "relative paths" in told
        assert "simplest structure that meets the brief" in told
        assert "ask one clear question before you build" in told and "not a cautious preview" in told
        assert "at desktop width, at phone width and on a wide screen (width 2560)" in told and "a script that passes is not the same as looking" in told
        assert "delete the ones you made when you finish" in told

    assert "share_file so they get a download link" in own and "share_file so they get a download link" not in theirs
    assert "say which file to open and where it is" in theirs
    assert with_autonomy("You are Mac.", False) == "You are Mac."
