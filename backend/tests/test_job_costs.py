import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.evaluation.bench import store
from app.persistence.database import get_session
from app.persistence.models import Agent, JobCost, User
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import job_costs, pricing
from app.runtime.loop import AgentResult
from app.runtime.pricing import Budget
from app.runtime.types import ModelInfo, ModelReply
from main import app

MODEL = "gpt-6.2-sol"  # a model the built-in table has a price for
USAGE = {"input": 4000, "cached": 1000, "output": 500}


@pytest.fixture(autouse=True)
def no_benchmark_runs(tmp_path, monkeypatch):
    """The estimates here must not depend on benchmark runs that happen to be on this machine."""
    monkeypatch.setattr(store, "RUNS_FILE", tmp_path / "runs.jsonl")


@pytest.fixture
def provider(session, monkeypatch):
    fake = FakeProvider(
        [ModelReply(message=f"answer {n}", usage=dict(USAGE)) for n in range(1, 6)],
        models=[ModelInfo(id=MODEL, provider="fake", kind="chat")],
    )
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def save_agent(session, name="Atlas", autonomous=False, owner=None, model=MODEL):
    agent = Agent(
        name=name, description="", gender="female", model_id=model, voice_id=None, headshot="",
        system_prompt="Be precise.", autonomous=autonomous, owner_id=owner,
    )
    session.add(agent)
    session.commit()

    return agent


def paid(session, agent, dollars, run_id=None, requests=1, model=None):
    session.add(JobCost(
        agent_id=agent.id, run_id=run_id or uuid.uuid4(), model_id=model or agent.model_id, autonomous=bool(agent.autonomous),
        status="finished", dollars=dollars, requests=requests,
    ))
    session.commit()


def say(agent, text="hello"):
    return TestClient(app).post("/chat", json={"message": text, "agent_id": str(agent.id)})


# Writing down what a job cost.

def test_a_chat_records_what_it_cost_and_reports_it_with_the_reply(provider, session):
    agent = save_agent(session)
    spent = round(pricing.cost_of(pricing.price_for(MODEL), USAGE), 6)

    reply = say(agent).json()

    cost = reply["log"]["cost"]
    assert cost["dollars"] == spent and spent > 0
    assert cost["tokens"] == USAGE and cost["price_is_a_guess"] is False
    assert cost["basis"] == "a first guess for a small job, with no runs to go on yet" and cost["over"] is False

    row = session.scalars(select(JobCost)).one()
    assert (row.agent_id, row.model_id, row.status, row.dollars, row.requests, row.steps) == (agent.id, MODEL, "finished", spent, 1, 0)
    assert (row.input_tokens, row.cached_tokens, row.output_tokens) == (4000, 1000, 500)
    assert str(row.run_id) == reply["run"]["id"] and row.estimate == cost["estimate"] and row.autonomous is False


def test_the_second_job_is_estimated_from_the_first(provider, session):
    agent = save_agent(session)

    first = say(agent).json()["log"]["cost"]
    second = say(agent).json()["log"]["cost"]

    assert second["basis"] == "1 earlier chat message by this agent on this model"
    assert second["estimate"] == round(first["dollars"], 4) and second["high"] == round(first["dollars"] * 1.5, 4)


def test_a_model_that_reports_no_tokens_has_no_cost_to_show(session):
    agent = save_agent(session)

    cost = job_costs.record(session, agent, uuid.uuid4(), AgentResult(text="hi"), Budget(MODEL), 1.5, None)
    session.commit()

    assert cost["dollars"] is None and cost["estimate"] is None and cost["over"] is False
    assert session.scalars(select(JobCost)).one().requests == 0


def test_a_job_over_its_high_estimate_is_flagged(session):
    agent = save_agent(session)
    budget = Budget(MODEL)
    budget.add({"input": 1_000_000, "cached": 0, "output": 100_000})
    guess = {"dollars": 0.10, "high": 0.15, "basis": "3 earlier chat messages by this agent on this model", "runs": 3}

    cost = job_costs.record(session, agent, uuid.uuid4(), AgentResult(text="done", steps=[{}, {}]), budget, 12.345, guess)
    session.commit()

    row = session.scalars(select(JobCost)).one()
    assert cost["over"] is True and cost["estimate"] == 0.10 and cost["high"] == 0.15
    assert (row.steps, row.seconds, row.estimate) == (2, 12.35, 0.10)


def test_a_stopped_run_is_recorded_as_stopped(session):
    agent = save_agent(session)
    result = AgentResult(text="Stopped", stopped_early=True, stop_reason="budget")

    job_costs.record(session, agent, uuid.uuid4(), result, Budget(MODEL), 1, None)
    session.commit()

    assert session.scalars(select(JobCost)).one().status == "stopped"


def test_keeping_the_books_never_breaks_a_chat(session, monkeypatch):
    agent = save_agent(session)
    monkeypatch.setattr(session, "add", lambda row: (_ for _ in ()).throw(RuntimeError("database is away")))
    budget = Budget(MODEL)
    budget.add(USAGE)

    cost = job_costs.record(session, agent, uuid.uuid4(), AgentResult(text="hi"), budget, 1, None)

    assert cost["dollars"] > 0


def test_deleting_an_agent_removes_its_cost_lines(session):
    agent = save_agent(session)
    paid(session, agent, 0.5)

    session.delete(agent)
    session.commit()

    assert session.scalars(select(JobCost)).all() == []


# Estimating the next job.

def test_an_agent_is_estimated_from_its_own_jobs_first(session):
    agent, other = save_agent(session), save_agent(session, "Other")

    for dollars in (0.10, 0.30, 0.20):
        paid(session, agent, dollars)
    paid(session, other, 9.00)

    assert job_costs.estimate_for(session, agent) == {
        "dollars": 0.2, "high": 0.3, "basis": "3 earlier chat messages by this agent on this model", "runs": 3,
    }


def test_the_stretches_of_a_resumed_run_count_as_one_job(session):
    agent = save_agent(session, autonomous=True)
    run = uuid.uuid4()
    paid(session, agent, 1.00, run)
    paid(session, agent, 0.50, run)
    paid(session, agent, 0.40)

    found = job_costs.estimate_for(session, agent)

    assert found["runs"] == 2 and found["dollars"] == 0.95 and found["basis"] == "2 earlier autonomous jobs by this agent on this model"


def test_jobs_on_another_model_in_another_mode_or_with_no_token_counts_are_left_out(session):
    agent = save_agent(session, autonomous=True)
    paid(session, agent, 5.00, model="some-other-model")
    paid(session, agent, 7.00, requests=0)
    chatty = save_agent(session, "Chatty")
    paid(session, chatty, 0.01)

    found = job_costs.estimate_for(session, agent)

    assert found["runs"] == 0 and found["basis"] == "a first guess for a medium job, with no runs to go on yet"


def test_a_new_agent_borrows_from_the_same_owners_other_agents_only(session):
    mine, theirs = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([mine, theirs])
    session.commit()
    old, new, stranger = save_agent(session, "Old", owner=mine.id), save_agent(session, "New", owner=mine.id), save_agent(session, "Not mine", owner=theirs.id)
    paid(session, old, 0.40)
    paid(session, stranger, 50.00)

    found = job_costs.estimate_for(session, new)

    assert found["dollars"] == 0.4 and found["basis"] == "1 earlier chat message by your other agents on this model"
    assert job_costs.estimate_for(session, stranger)["dollars"] == 50.0


def test_only_the_newest_jobs_count(session):
    agent = save_agent(session)
    paid(session, agent, 100.00)

    for _ in range(job_costs.RECENT_JOBS):
        paid(session, agent, 0.10)

    found = job_costs.estimate_for(session, agent)

    assert found["runs"] == job_costs.RECENT_JOBS and found["high"] == 0.1


def test_with_nothing_else_the_benchmark_prices_the_job(session):
    agent = save_agent(session, autonomous=True)
    store.save_run({"task": "t", "model": MODEL, "size": "medium", "kind": "code", "cost": 0.75, "passed": True, "tokens": USAGE})

    found = job_costs.estimate_for(session, agent)

    assert found["dollars"] == 0.75 and found["basis"] == "1 earlier medium jobs on this model"


# The route.

def test_the_route_gives_the_estimate_and_the_cap_for_an_autonomous_agent(provider, session):
    worker, chatter = save_agent(session, autonomous=True), save_agent(session, "Chatter", model="a-model-nobody-has-priced")
    paid(session, worker, 2.50)
    client = TestClient(app)

    assert client.get(f"/agents/{worker.id}/estimate").json() == {
        "dollars": 2.5, "high": 3.75, "basis": "1 earlier autonomous job by this agent on this model", "runs": 1,
        "cap": 20.0, "price_is_a_guess": False,
    }

    other = client.get(f"/agents/{chatter.id}/estimate").json()

    assert other["cap"] is None and other["price_is_a_guess"] is True and other["runs"] == 0
    assert client.get(f"/agents/{uuid.uuid4()}/estimate").status_code == 404


def test_with_sign_in_on_an_estimate_is_only_for_the_agents_owner(provider, session, monkeypatch):
    from app.auth.sessions import COOKIE, start_session

    monkeypatch.setenv("AUTH", "on")
    joe, sam = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([joe, sam])
    session.commit()
    agent = save_agent(session, owner=joe.id)
    paid(session, agent, 1.00)

    def get(user=None, path=f"/agents/{agent.id}/estimate"):
        client = TestClient(app)

        if user is not None:
            client.cookies.set(COOKIE, start_session(session, user))

        return client.get(path)

    assert get(joe).json()["dollars"] == 1.0
    assert get(sam).status_code == 404  # the same answer as for an agent that does not exist
    assert get().status_code == 401
    assert get(path="/bench/suggest").status_code == 401 and get(sam, "/bench/suggest").status_code == 200


# A run that is cut off part way.

def test_a_runs_bill_is_saved_as_it_grows_so_a_run_that_is_cut_off_is_still_billed(session):
    agent = save_agent(session, autonomous=True)
    budget = Budget(MODEL)
    run_id = uuid.uuid4()

    bill = job_costs.begin(session, agent, run_id, budget, {"dollars": 0.5, "high": 0.75, "basis": "b", "runs": 1})
    budget.add(USAGE)
    budget.add_extra("team", 0.02)
    budget.add(USAGE)
    # The server stops here: record() is never reached
    session.expire_all()
    row = session.scalars(select(JobCost)).one()

    assert row.id == bill and row.status == "running" and row.run_id == run_id and row.estimate == 0.5
    assert row.dollars == round(2 * pricing.cost_of(pricing.price_for(MODEL), USAGE) + 0.02, 6) and row.requests == 2
    assert (row.input_tokens, row.cached_tokens, row.output_tokens) == (8000, 2000, 1000)


def test_a_run_that_finishes_closes_the_line_it_opened_instead_of_adding_another(session):
    agent = save_agent(session)
    budget = Budget(MODEL)
    run_id = uuid.uuid4()
    bill = job_costs.begin(session, agent, run_id, budget, None)
    budget.add(USAGE)

    job_costs.record(session, agent, run_id, AgentResult(text="done", steps=[{}], trace=[{"kind": "model", "usage": USAGE}]), budget, 3.21, None, bill)
    session.commit()
    session.expire_all()
    row = session.scalars(select(JobCost)).one()

    assert (row.status, row.steps, row.seconds, row.requests) == ("finished", 1, 3.21, 1) and budget.on_spend is None
    assert (row.input_tokens, row.cached_tokens, row.output_tokens) == (4000, 1000, 500)


def test_a_resumed_run_adds_to_what_the_cut_off_stretch_already_cost(session):
    agent = save_agent(session, autonomous=True)
    run_id = uuid.uuid4()
    first, second = Budget(MODEL), Budget(MODEL)
    job_costs.begin(session, agent, run_id, first, None)
    first.add(USAGE)
    bill = job_costs.begin(session, agent, run_id, second, None)
    second.add(USAGE)
    job_costs.record(session, agent, run_id, AgentResult(text="done"), second, 1, None, bill)
    session.commit()

    found = job_costs.estimate_for(session, agent)

    assert found["runs"] == 1 and found["dollars"] == round(2 * pricing.cost_of(pricing.price_for(MODEL), USAGE), 4)


def test_a_chat_leaves_one_finished_line_in_the_books(provider, session):
    agent = save_agent(session)

    say(agent)

    assert [row.status for row in session.scalars(select(JobCost))] == ["finished"]


def test_books_that_cannot_be_written_never_break_a_run(session, monkeypatch):
    agent = save_agent(session)
    budget = Budget(MODEL)
    job_costs.begin(session, agent, uuid.uuid4(), budget, None)
    budget.on_spend = lambda usage: (_ for _ in ()).throw(RuntimeError("database is away"))

    budget.add(USAGE)

    assert budget.requests == 1 and budget.spent > 0


def test_a_cost_line_left_open_by_a_shutdown_is_marked_and_keeps_what_was_spent(session):
    from app.persistence.models import JobCost
    from app.runtime.checkpoints import recover_interrupted

    session.add_all([
        JobCost(agent_id=uuid.uuid4(), run_id=uuid.uuid4(), model_id="fake-chat", status="running", dollars=1.25, requests=4),
        JobCost(agent_id=uuid.uuid4(), run_id=uuid.uuid4(), model_id="fake-chat", status="finished", dollars=0.5, requests=1),
    ])
    session.commit()
    recover_interrupted(session)

    assert sorted((line.status, line.dollars) for line in session.query(JobCost).all()) == [("finished", 0.5), ("interrupted", 1.25)]
