import asyncio
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.api import stream
from app.persistence.database import get_session
from app.persistence.models import Agent, User
from app.runtime.approvals import approvals
from app.runtime.jobs import jobs
from app.runtime.runs import runs
from main import app

AGENT = uuid.uuid4()


@pytest.fixture(autouse=True)
def nothing_running():
    for held in (runs.items, approvals.items, jobs.items):
        held.clear()

    yield

    for held in (runs.items, approvals.items, jobs.items):
        held.clear()


def read(message):
    assert message.startswith("data: ") and message.endswith("\n\n")  # the shape EventSource reads

    return json.loads(message[len("data: "):])


def follow(script, beat_clock=None):
    """Follows the stream for one look per step of the script. Each step is run before its look, the way things happen
    to a run between two looks. Returns every message that was sent."""
    steps = iter(script)

    async def gone():
        step = next(steps, None)

        if step is None:
            return True

        step()

        return False

    async def collect():
        return [read(message) async for message in stream.follow(AGENT, gone, look=0, **({"clock": beat_clock} if beat_clock else {}))]

    return asyncio.run(collect())


def nothing():
    pass


def test_the_page_is_told_at_once_where_things_stand():
    sent = follow([nothing])

    assert sent == [{"activity": {"running": False, "steps": 0, "tool": None, "detail": None, "seconds": 0, "events": []}, "approvals": [], "job": {"status": "none"}}]


def test_each_step_is_sent_as_it_happens_and_nothing_is_sent_when_nothing_changed():
    def start():
        runs.start(AGENT)

    def read_a_file():
        runs.current(AGENT).record({"kind": "tool", "name": "read_file", "arguments": {"path": "notes.md"}})

    def finish_it():
        runs.current(AGENT).record({"kind": "result", "name": "read_file", "arguments": {"path": "notes.md"}, "result": "the notes"})

    def end():
        runs.finish(AGENT, runs.current(AGENT))

    sent = follow([nothing, start, nothing, nothing, read_a_file, nothing, finish_it, end, nothing])

    assert [(m["activity"]["running"], m["activity"]["steps"], m["activity"]["tool"]) for m in sent] == [
        (False, 0, None), (True, 0, None), (True, 1, "read_file"), (True, 1, None), (False, 0, None),
    ]
    assert [e["status"] for e in sent[2]["activity"]["events"]] == ["running"] and [e["status"] for e in sent[3]["activity"]["events"]] == ["ok"]


def test_a_question_for_the_user_is_sent_the_moment_it_is_asked_and_goes_when_answered():
    async def scene():
        sent = []
        asking = None

        async def gone():
            nonlocal asking

            if len(sent) == 1 and asking is None:
                asking = asyncio.create_task(approvals.ask(AGENT, "run_command", {"command": "npm test", "network": False}))
                await asyncio.sleep(0)  # the question is now waiting
            elif len(sent) == 2 and not asking.done():
                approvals.decide(sent[1]["approvals"][0]["id"], True)
                await asking

            return len(sent) == 3

        async for message in stream.follow(AGENT, gone, look=0):
            sent.append(read(message))

        return sent, asking.result()

    sent, answer = asyncio.run(scene())

    assert [len(m["approvals"]) for m in sent] == [0, 1, 0] and answer
    assert (sent[1]["approvals"][0]["tool"], sent[1]["approvals"][0]["arguments"]["command"]) == ("run_command", "npm test")


def test_a_clock_moving_is_not_news_but_a_running_job_is_still_sent_the_time_every_second():
    now = {"at": 100.0}

    def tick(seconds):
        return lambda: now.update(at=now["at"] + seconds)

    runs.start(AGENT)
    sent = follow([nothing, tick(0.4), tick(0.4), tick(0.4), tick(0.1)], beat_clock=lambda: now["at"])

    assert len(sent) == 2  # the first look, and one beat once a second had gone by. The looks between sent nothing


def test_with_nothing_running_the_connection_is_only_kept_alive():
    now = {"at": 0.0}

    def tick(seconds):
        return lambda: now.update(at=now["at"] + seconds)

    sent = follow([nothing, tick(5), tick(5), tick(4), tick(1.5)], beat_clock=lambda: now["at"])

    assert len(sent) == 2 and sent[1]["activity"]["running"] is False


def test_every_stream_ends_when_the_server_is_told_to_stop():
    """Otherwise one page left open would keep the server from ever stopping or reloading."""
    from uvicorn import Config, Server

    server = Server(Config(app))

    def stop_the_server():
        server.handle_exit(15, None)  # what the server does when it is told to stop

    looks = []

    def look():
        looks.append(1)

    try:
        sent = follow([look, stop_the_server, look, look, look])
    finally:
        stream.leaving.clear()

    assert len(sent) == 1 and len(looks) == 1  # the page had not gone, and still nothing more was looked for or sent
    assert server.should_exit is True  # and the server still stops as it always did


def test_the_clocks_are_found_wherever_they_are():
    live = {"activity": {"seconds": 4, "step_seconds": 1, "asked": 1, "waiting": {"reason": "busy", "retry_in": 3}, "steps": 2}, "approvals": [{"id": "a", "waiting_seconds": 9}]}

    assert stream.without_clocks(live) == {"activity": {"waiting": {"reason": "busy"}, "steps": 2}, "approvals": [{"id": "a"}]}


def test_the_stream_is_only_for_the_agents_owner(session, monkeypatch):
    from app.auth.sessions import COOKIE, start_session

    monkeypatch.setenv("AUTH", "on")
    app.dependency_overrides[get_session] = lambda: session
    joe, sam = User(username="joe", password_hash="x"), User(username="sam", password_hash="x")
    session.add_all([joe, sam])
    session.commit()
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="", owner_id=joe.id)
    session.add(agent)
    session.commit()

    try:
        stranger = TestClient(app)
        other = TestClient(app)
        other.cookies.set(COOKIE, start_session(session, sam))

        assert stranger.get(f"/agents/{agent.id}/stream").status_code == 401
        assert other.get(f"/agents/{agent.id}/stream").status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_the_stream_answers_as_server_sent_events_that_nothing_may_hold_back(session):
    """Asked for directly, without a connection to keep open: what matters is what kind of answer it is."""
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="")
    session.add(agent)
    session.commit()

    class Asked:
        async def is_disconnected(self):
            return True

    answer = asyncio.run(stream.stream(agent.id, Asked(), session, None))

    assert answer.media_type == "text/event-stream"
    assert answer.headers["cache-control"] == "no-cache, no-transform" and answer.headers["x-accel-buffering"] == "no"
