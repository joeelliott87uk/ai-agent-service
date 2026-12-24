import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import chat as chat_api
from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import mcp, vault
from app.runtime.approvals import can_remember
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from main import app

FAKE = f'"{sys.executable}" "{Path(__file__).with_name("fake_mcp_server.py")}"'


@pytest.fixture
def connected(session, monkeypatch):
    model = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    asked = []

    async def answer(agent_id, tool, arguments, **asking):
        asked.append(tool)

        return True

    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: model})
    monkeypatch.setattr(chat_api.approvals, "ask", answer)
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="x", tools=["run_command"])
    session.add(agent)
    session.commit()

    yield TestClient(app), agent, model, asked

    app.dependency_overrides.clear()
    registry.clear_cache()
    mcp.stop_all()
    mcp.SERVERS.clear()
    mcp.KINDS.clear()


def call(name, arguments):
    return ModelReply(tool_calls=[ToolCall(id=name[-4:], name=name, arguments={"arguments": arguments})])


def test_a_connected_servers_tools_are_offered_to_the_agent_and_called_through_the_same_cards(connected, session):
    client, agent, model, asked = connected
    vault.save(session, None, "FAKE_API_TOKEN", "tok-live-123456")

    assert client.put("/mcp/hosting", json={"command": FAKE, "secrets": ["FAKE_API_TOKEN"]}).json() == [{"name": "hosting", "command": FAKE, "secrets": ["FAKE_API_TOKEN"], "url": None, "enabled": True, "signed_in": None}]
    assert client.post("/mcp/hosting/check").json() == {"tools": [{"name": "search", "kind": "read"}, {"name": "execute-write", "kind": "change"}, {"name": "execute-destructive", "kind": "destroy"}]}

    model.replies = [
        call("hosting_search", '{"query": "vps snapshot"}'), call("hosting_execute_write", '{"operation": "snapshot", "params": {"vm": 7}}'),
        call("hosting_execute_destructive", '{"operation": "restore"}'), call("hosting_execute_write", '{"operation": "whoami"}'),
        call("hosting_execute_write", '{"operation": "explode"}'), call("hosting_search", "not json"), ModelReply(message="Snapshot taken."),
    ]
    reply = client.post("/chat", json={"message": "Snapshot the server", "agent_id": str(agent.id)}).json()
    results = [step["result"] for step in reply["steps"]]

    assert {"hosting_search", "hosting_execute_write", "hosting_execute_destructive"} <= set(model.tool_names[0])
    assert results[0] == 'search did {"query": "vps snapshot"}'
    assert results[1] == 'execute-write did {"operation": "snapshot", "params": {"vm": 7}}'
    assert results[2] == 'execute-destructive did {"operation": "restore"}'
    assert results[3] == "token [the secret FAKE_API_TOKEN, hidden]"  # it has the key, and the key is never shown
    assert results[4] == "Error: No such operation."
    assert results[5].startswith("Error: arguments must be a JSON object in text")
    assert asked == ["hosting_execute_write", "hosting_execute_destructive", "hosting_execute_write", "hosting_execute_write"]  # looking is not asked about

    assert can_remember("hosting_execute_write", {}) is True and can_remember("hosting_execute_destructive", {}) is False  # asked every time
    described = next(tool for tool in mcp.tools(session, None) if tool.name == "hosting_execute_destructive")

    assert "From the user's hosting server. Run one operation that removes something." in described.description and "the user is asked every time" in described.description
    assert '"operation":{"type":"string"}' in described.description
    assert described.parameters["required"] == ["arguments"]  # one shape for every tool, which every model accepts


def test_a_server_that_will_not_start_says_why_and_never_stops_a_chat(connected, session):
    client, agent, model, _ = connected

    client.put("/mcp/ghost", json={"command": "no-such-program-here --flag", "secrets": []})
    client.put("/mcp/keyless", json={"command": FAKE, "secrets": ["MISSING_KEY"]})

    assert client.post("/mcp/ghost/check").json()["detail"] == "The ghost server is not working: no-such-program-here was not found on this machine. Install it first, then try again.."
    assert "it needs the secret MISSING_KEY, which is not saved under Secrets" in client.post("/mcp/keyless/check").json()["detail"]

    model.replies = [ModelReply(message="Hello.")]

    assert client.post("/chat", json={"message": "Hi", "agent_id": str(agent.id)}).json()["response"] == "Hello."
    assert not any(name.startswith(("ghost_", "keyless_")) for name in model.tool_names[0])


def test_servers_are_named_plainly_can_be_removed_and_one_owner_cannot_have_too_many(connected, session):
    client, _, _, _ = connected

    assert client.put("/mcp/Bad Name", json={"command": FAKE, "secrets": []}).status_code == 422
    assert client.put("/mcp/ok", json={"command": "  ", "secrets": []}).status_code == 422
    assert client.put("/mcp/ok", json={"command": FAKE, "secrets": ["lowercase"]}).status_code == 422

    client.put("/mcp/ok", json={"command": FAKE, "secrets": []})
    client.post("/mcp/ok/check")
    started = list(mcp.SERVERS.values())[0]

    assert started.alive() and client.delete("/mcp/ok").json() == [] and client.delete("/mcp/ok").status_code == 404

    started.process.wait(5)

    assert not started.alive() and client.post("/mcp/ok/check").status_code == 404


@pytest.mark.parametrize("tool, kind", [
    ({"name": "search"}, "read"), ({"name": "execute-read"}, "read"), ({"name": "vps_list"}, "read"), ({"name": "execute-write"}, "change"),
    ({"name": "execute"}, "change"), ({"name": "multi-execute-destructive"}, "destroy"), ({"name": "delete_snapshot"}, "destroy"),
    ({"name": "anything", "annotations": {"readOnlyHint": True}}, "read"), ({"name": "search", "annotations": {"destructiveHint": True}}, "destroy"),
])
def test_how_careful_to_be_with_a_tool_comes_from_what_its_server_says_and_its_name(tool, kind):
    assert mcp.kind_of(tool) == kind


def test_with_sign_in_off_what_is_saved_serves_an_agent_that_has_an_owner(connected, session, tmp_path):
    client, agent, model, _ = connected
    agent.owner_id = uuid.uuid4()  # made while sign-in was on. Secrets and servers saved since belong to nobody
    session.commit()
    vault.save(session, None, "FAKE_API_TOKEN", "tok-live-123456")
    vault.save(session, None, "SERVER_HOST", "203.0.113.9")
    vault.save(session, None, "SERVER_SSH_KEY", "-----BEGIN OPENSSH PRIVATE KEY----- AAAA -----END OPENSSH PRIVATE KEY-----")
    client.put("/mcp/hosting", json={"command": FAKE, "secrets": ["FAKE_API_TOKEN"]})
    model.replies = [call("hosting_execute_write", '{"operation": "whoami"}'), ModelReply(message="Done.")]

    reply = client.post("/chat", json={"message": "Who am I", "agent_id": str(agent.id), "folder": str(tmp_path)}).json()

    assert reply["steps"][0]["result"] == "token [the secret FAKE_API_TOKEN, hidden]"
    assert "server_command" in model.tool_names[0]


def test_a_server_with_one_tool_for_everything_is_judged_by_the_operation_each_call_names(connected):
    mcp.KINDS.update({"host_execute": "change", "host_multi": "change", "host_search": "read", "host_wipe": "destroy"})

    def kind(name, given):
        import json

        return mcp.careful(name, {"arguments": json.dumps(given)})

    assert kind("host_execute", {"operation": "vps_backups_list", "params": {"virtualMachineId": 7}}) == "read"  # looking is not asked about
    assert kind("host_execute", {"operation": "vps_snapshots_get", "params": {"note": "delete nothing"}}) == "read"  # what it is handed is not a name
    assert kind("host_execute", {"operation": "vps_snapshots_create", "params": {}}) == "change"
    assert kind("host_execute", {"operation": "vps_backups_restore", "params": {}}) == "destroy"
    assert kind("host_execute", {"operation": "vps_snapshots_delete"}) == "destroy"
    assert kind("host_execute", {"operation": "vps_virtual-machines_recreate"}) == "destroy"
    assert kind("host_execute", {}) == "change" and mcp.careful("host_execute", {"arguments": "not json"}) == "change"
    assert kind("host_multi", {"calls": [{"operation": "vps_backups_list"}, {"operation": "vps_firewall_get"}]}) == "read"
    assert kind("host_multi", {"calls": [{"operation": "vps_backups_list"}, {"operation": "vps_firewall_delete"}]}) == "destroy"
    assert kind("host_search", {"query": "delete"}) == "read" and kind("host_wipe", {"operation": "list"}) == "destroy"  # a tool that says what it is stays that
    assert mcp.careful("run_command", {"command": "ls"}) is None

    assert can_remember("host_execute", {"arguments": '{"operation": "vps_snapshots_create"}'}) is True
    assert can_remember("host_execute", {"arguments": '{"operation": "vps_backups_restore"}'}) is False  # asked every time


# ---- found after phase 5 was tried with real services ----

def test_tool_names_too_long_or_the_same_are_told_apart_and_odd_entries_are_left_out():
    class Row:
        name = "github"

    class Server:
        def listed(self):
            long = "x" * 70
            return [{"name": long + "_one"}, {"name": long + "_two"}, {"name": "a.b"}, {"name": "a b"}, "not a tool", {"description": "no name"}]

    made = mcp.offered(Row(), Server())
    names = [tool.name for tool in made]

    assert len(made) == 4 and len(set(names)) == 4 and all(len(name) <= 64 for name in names)


def test_a_server_that_breaks_in_an_unexpected_way_never_stops_a_chat(session, monkeypatch):
    mcp.save(session, None, "broken", "python broken.py", [])
    monkeypatch.setattr(mcp, "running", lambda row, secrets: (_ for _ in ()).throw(KeyError("what a server sent")))

    assert mcp.tools(session, None) == []


def test_only_so_many_connected_tools_are_offered_at_once(session, monkeypatch):
    class Many:
        def listed(self):
            return [{"name": f"tool_{number}"} for number in range(60)]

    mcp.save(session, None, "one", "python one.py", [])
    mcp.save(session, None, "two", "python two.py", [])
    monkeypatch.setattr(mcp, "running", lambda row, secrets: Many())

    assert len(mcp.tools(session, None)) == mcp.MOST_OFFERED
