import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Agent, Secret
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import vault
from app.runtime.loop import run_loop
from app.runtime.types import ModelInfo, ModelReply, Tool, ToolCall
from app.tools import file_tools, sandbox_tools
from main import app

KEY = "sk_test_51Nabc123XYZsecretvalue"


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


def test_a_secret_is_saved_once_and_only_its_name_ever_comes_back(client, session):
    saved = client.put("/secrets/STRIPE_SECRET_KEY", json={"value": f"  {KEY}\n"})
    listed = client.get("/secrets")

    assert saved.status_code == 200 and [item["name"] for item in listed.json()] == ["STRIPE_SECRET_KEY"]
    assert KEY not in saved.text and KEY not in listed.text and set(listed.json()[0]) == {"name", "updated_at"}
    assert session.query(Secret).one().value == KEY  # kept as typed, less the space round it

    client.put("/secrets/STRIPE_SECRET_KEY", json={"value": "sk_test_replaced"})
    client.put("/secrets/APP_SECRET", json={"value": "another-value"})
    session.expire_all()

    assert vault.load(session, None) == {"APP_SECRET": "another-value", "STRIPE_SECRET_KEY": "sk_test_replaced"}
    assert [item["name"] for item in client.delete("/secrets/APP_SECRET").json()] == ["STRIPE_SECRET_KEY"]
    assert client.delete("/secrets/APP_SECRET").status_code == 404


@pytest.mark.parametrize("name, value, words", [
    ("stripe key", KEY, "capital letters, digits and underscores"),
    ("PATH", KEY, "capital letters, digits and underscores"),
    ("STRIPE_KEY", "abc", "between 6 and 8000 characters"),
])
def test_a_name_or_value_that_would_cause_trouble_is_refused(client, name, value, words):
    refused = client.put(f"/secrets/{name}", json={"value": value})

    assert refused.status_code == 422 and words in refused.json()["detail"] and client.get("/secrets").json() == []


def holding(**held):
    return vault.current.set(held)


def test_any_secret_in_a_text_is_replaced_by_which_one_it_was():
    held = holding(STRIPE_SECRET_KEY=KEY, SHORTER=KEY[:12])

    try:
        assert vault.hide(f"key={KEY} and {KEY[:12]}!") == "key=[the secret STRIPE_SECRET_KEY, hidden] and [the secret SHORTER, hidden]!"
        assert vault.hide("nothing here") == "nothing here" and vault.hide(None) is None
    finally:
        vault.current.reset(held)

    assert vault.hide(f"key={KEY}") == f"key={KEY}"  # outside a run there is nothing to hide


def test_a_command_is_given_the_secrets_by_name_and_docker_gets_the_values_from_its_own_environment(monkeypatch, tmp_path):
    started = []

    class Ran:
        returncode = 0

        def __init__(self, args, **options):
            started.append((args, options.get("env")))
            self.stdout = __import__("io").BytesIO(b"ok\n")

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(sandbox_tools.subprocess, "Popen", Ran)
    monkeypatch.setattr(sandbox_tools, "_ready", {sandbox_tools.env_volume(tmp_path)})
    held = holding(STRIPE_SECRET_KEY=KEY)

    try:
        asyncio.run(sandbox_tools.run_command("python app.py", False, workspace=tmp_path, dev=True))
    finally:
        vault.current.reset(held)

    args, env = next((args, env) for args, env in started if args[1] == "run")

    assert args[args.index("STRIPE_SECRET_KEY") - 1] == "-e" and not any(KEY in part for part in args)  # the name only: no value on a command line
    assert env["STRIPE_SECRET_KEY"] == KEY and "PATH" in env  # the value travels in Docker's own environment

    started.clear()
    asyncio.run(sandbox_tools.run_command("python app.py", False, workspace=tmp_path, dev=True))

    assert all(env is None for _, env in started) and "STRIPE_SECRET_KEY" not in started[-1][0]  # with no secrets nothing is passed


def test_a_secret_a_tool_gives_back_never_reaches_the_model_or_the_feed():
    leak = Tool(name="print_env", description="Prints the environment.", parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False}, function=lambda: f"STRIPE_SECRET_KEY={KEY}\nDONE")
    model = FakeProvider([ModelReply(tool_calls=[ToolCall(id="1", name="print_env", arguments={})]), ModelReply(message="Finished.")])
    seen = []
    held = holding(STRIPE_SECRET_KEY=KEY)

    try:
        result = asyncio.run(run_loop(model, [{"role": "user", "content": "go"}], [leak], progress=seen.append))
    finally:
        vault.current.reset(held)

    everything = json.dumps([model.calls, seen, result.steps, result.text], default=str)

    assert KEY not in everything and "STRIPE_SECRET_KEY=[the secret STRIPE_SECRET_KEY, hidden]\\nDONE" in everything


def test_an_agent_is_told_the_names_it_can_use_and_never_a_value(client, session, monkeypatch, tmp_path):
    model = FakeProvider([ModelReply(message="Ready.")], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: model})
    monkeypatch.setattr(file_tools, "WORKSPACE", tmp_path)
    registry.clear_cache()
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.", tools=["run_command"])
    session.add(agent)
    session.commit()
    client.put("/secrets/STRIPE_SECRET_KEY", json={"value": KEY})
    seen = {}
    answer = model.complete

    async def noting(messages, tools, system=None):
        seen.update(tools={tool.name: tool.description for tool in tools}, system=system, messages=messages)

        return await answer(messages, tools, system)

    monkeypatch.setattr(model, "complete", noting)

    assert client.post("/chat", json={"message": "hello", "agent_id": str(agent.id)}).status_code == 200
    assert "These secrets are set as environment variables in every command and server you run: STRIPE_SECRET_KEY." in seen["tools"]["run_command"]
    assert "STRIPE_SECRET_KEY" in seen["tools"]["start_server"] and "never copy one into a file" in seen["tools"]["run_command"]
    assert KEY not in json.dumps([seen["tools"], seen["system"], seen["messages"]], default=str)
    registry.clear_cache()


def test_an_agent_with_no_secrets_is_told_nothing_about_them():
    assert vault.told() == "" and vault.names() == []
