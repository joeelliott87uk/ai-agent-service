import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.media import headshots
from app.persistence.database import get_session
from app.persistence.models import Agent, JobCost, UsageEntry, User
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import ledger, pricing
from app.runtime.pricing import charge, current_budget
from app.runtime.types import ModelInfo
from main import app

IMAGE_PRICE = pricing.TOOL_PRICES["image"]


@pytest.fixture
def client(session, monkeypatch, tmp_path):
    fake = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    monkeypatch.setattr(pricing, "OVERRIDE_FILE", tmp_path / "prices.json")
    monkeypatch.setattr(headshots, "HEADSHOT_DIR", tmp_path)
    registry.clear_cache()
    headshots.limiter.hits.clear()
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()
    registry.clear_cache()


@pytest.fixture
def paid_images(monkeypatch):
    """Stands in for the image model: makes a picture and charges for it, as the real call does."""
    async def generate(prompt):
        charge("image", headshots.IMAGE_MODEL)

        return b"fake-png"

    monkeypatch.setattr(headshots, "generate_image", generate)


def entries(session):
    return [(e.context, e.kind, e.dollars, e.model_id, e.price_is_a_guess) for e in session.scalars(select(UsageEntry))]


def test_metering_counts_what_is_spent_inside_it_and_nothing_after():
    with ledger.metered("some-model") as spend:
        charge("image", "an-image-model-nobody-has-priced")
        charge("search", "some-model")

    assert spend.extras == {"image": IMAGE_PRICE, "search": 0.01} and current_budget.get() is None
    assert charge("image", "an-image-model-nobody-has-priced") == 0.0


def test_a_headshot_made_from_the_agent_form_goes_in_the_ledger(client, session, paid_images):
    response = client.post("/headshots", json={"mode": "prompt", "prompt": "a friendly engineer"})

    assert response.status_code == 200 and response.json()["url"].startswith("/media/headshots/")
    assert entries(session) == [("agent_headshot_creation", "image", IMAGE_PRICE, headshots.IMAGE_MODEL, True)]


def test_a_headshot_that_fails_after_it_was_paid_for_is_still_written_down(client, session, monkeypatch):
    async def paid_then_broke(prompt):
        charge("image", headshots.IMAGE_MODEL)

        raise RuntimeError("the picture came back unreadable")

    monkeypatch.setattr(headshots, "generate_image", paid_then_broke)

    assert client.post("/headshots", json={"mode": "prompt", "prompt": "x"}).status_code == 502
    assert [entry[:3] for entry in entries(session)] == [("agent_headshot_creation", "image", IMAGE_PRICE)]


def test_a_headshot_that_cost_nothing_writes_nothing(client, session, fake_images):
    assert client.post("/headshots", json={"mode": "prompt", "prompt": "x"}).status_code == 200
    assert entries(session) == []


def test_the_headshot_made_for_a_new_agent_is_tied_to_that_agent(client, session, paid_images):
    made = client.post("/agents", json={"name": "Atlas", "gender": "female", "model_id": "fake-chat", "system_prompt": "Be precise."})

    assert made.status_code == 201
    entry = session.scalars(select(UsageEntry)).one()
    assert (entry.context, entry.dollars, str(entry.agent_id)) == ("agent_headshot_creation", IMAGE_PRICE, made.json()["id"])


def test_an_agent_that_comes_with_its_own_headshot_costs_nothing(client, session, paid_images):
    client.post("/agents", json={"name": "Atlas", "gender": "female", "model_id": "fake-chat", "system_prompt": "x", "headshot": "/media/headshots/mine.png"})

    assert entries(session) == []


def test_usage_adds_up_runs_and_what_was_spent_outside_them(client, session, paid_images):
    agent = Agent(name="A", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="x", system_prompt="x")
    session.add(agent)
    session.commit()
    session.add_all([JobCost(agent_id=agent.id, model_id="fake-chat", status="finished", dollars=dollars) for dollars in (0.25, 0.5)])
    session.commit()
    client.post("/headshots", json={"mode": "prompt", "prompt": "x"})
    client.post("/headshots", json={"mode": "prompt", "prompt": "y"})

    assert client.get("/usage").json() == {
        "jobs": 0.75,
        "outside_jobs": {"agent_headshot_creation": {"dollars": round(2 * IMAGE_PRICE, 6), "entries": 2}},
        "total": round(0.75 + 2 * IMAGE_PRICE, 6),
    }


def test_with_sign_in_on_each_user_sees_only_their_own_spend(client, session, paid_images, monkeypatch):
    from app.auth.sessions import COOKIE, start_session

    monkeypatch.setenv("AUTH", "on")
    joe, sam = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([joe, sam])
    session.commit()

    def as_user(user):
        made = TestClient(app)
        made.cookies.set(COOKIE, start_session(session, user))

        return made

    as_user(joe).post("/headshots", json={"mode": "prompt", "prompt": "x"})

    assert session.scalars(select(UsageEntry)).one().owner_id == joe.id
    assert as_user(joe).get("/usage").json()["total"] == IMAGE_PRICE
    assert as_user(sam).get("/usage").json() == {"jobs": 0.0, "outside_jobs": {}, "total": 0.0}
    assert TestClient(app).get("/usage").status_code == 401


def test_a_ledger_that_cannot_be_written_never_breaks_the_thing_being_paid_for(session, monkeypatch):
    with ledger.metered("m") as spend:
        charge("image", "an-image-model-nobody-has-priced")

    monkeypatch.setattr(session, "add", lambda row: (_ for _ in ()).throw(RuntimeError("database is away")))

    assert ledger.record(session, "agent_headshot_creation", spend) == 0.0
