import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import swarm
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from main import app

COSTLY = {"input": 0, "cached": 0, "output": 50_000}  # two dollars at the price assumed for a model nobody has priced


def job():
    return [
        ModelReply(tool_calls=[ToolCall(id="1", name="remember", arguments={"text": "The client likes teal."})], usage=dict(COSTLY)),
        ModelReply(message="All done.", usage=dict(COSTLY)),
    ]


@pytest.fixture
def worker(session, monkeypatch):
    model = FakeProvider(job(), models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: model})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.", tools=["remember"], autonomous=True)
    session.add(agent)
    session.commit()

    yield TestClient(app), agent, model

    app.dependency_overrides.clear()
    registry.clear_cache()


def test_a_job_stops_at_the_budget_it_was_sent_with_and_says_what_it_spent(worker):
    client, agent, model = worker
    reply = client.post("/chat", json={"message": "Build it", "agent_id": str(agent.id), "budget_dollars": 1}).json()

    assert reply["response"].startswith("Stopped: the job reached its budget of $1 (about $2.00 spent).") and len(model.calls) == 1
    assert reply["log"]["cost"]["dollars"] == 2.0

    waiting = client.get(f"/agents/{agent.id}/paused").json()

    assert [(run["goal"], run["spent"]) for run in waiting] == [("Build it", 2.0)]  # the card for the stopped job shows what it has spent


def test_a_job_with_no_budget_of_its_own_has_the_one_in_the_settings(worker, session):
    client, agent, model = worker

    assert client.post("/chat", json={"message": "Build it", "agent_id": str(agent.id)}).json()["response"] == "All done."  # twenty dollars by default

    swarm.save(session, agent.owner_id, {**swarm.DEFAULTS, "job_budget_dollars": 1.5})
    model.replies = job()

    assert client.get(f"/agents/{agent.id}/estimate").json()["cap"] == 1.5
    assert client.post("/chat", json={"message": "Again", "agent_id": str(agent.id)}).json()["response"].startswith("Stopped: the job reached its budget of $1.5")


def test_a_budget_must_be_an_amount(worker):
    client, agent, model = worker

    assert client.post("/chat", json={"message": "Build it", "agent_id": str(agent.id), "budget_dollars": 0}).status_code == 422
