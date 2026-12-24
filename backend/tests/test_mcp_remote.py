import json
import urllib.parse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.runtime import mcp, mcp_remote, vault
from main import app

SERVER = "https://mcp.tools.example/mcp"
SIGN_IN = "https://login.example"


class Service:
    """Stands in for a service on the internet: its tool server, and the sign-in service in front of it. It follows the
    published rules, so what is tested is that the app does too."""

    def __init__(self, needs_key=True, registers=True, lasts=3600, streams=False):
        self.needs_key, self.registers, self.lasts, self.streams = needs_key, registers, lasts, streams
        self.keys, self.codes, self.renewing = {"first-key"}, {}, {}
        self.asked, self.issued = [], 0

    def give(self, renewal=True):
        self.issued += 1
        key = f"key-{self.issued}"
        self.keys.add(key)
        self.renewing[f"renew-{self.issued}"] = True

        return httpx.Response(200, json={"access_token": key, "token_type": "Bearer", "expires_in": self.lasts, **({"refresh_token": f"renew-{self.issued}"} if renewal else {})})

    def answer(self, request):
        url, path = str(request.url), request.url.path
        self.asked.append((request.method, url.split("?")[0]))

        if url.startswith(SERVER) and request.method == "POST":
            key = request.headers.get("authorization", "").removeprefix("Bearer ")

            if self.needs_key and key not in self.keys:
                return httpx.Response(401, headers={"WWW-Authenticate": f'Bearer resource_metadata="https://mcp.tools.example/.well-known/oauth-protected-resource/mcp"'})

            message = json.loads(request.content)

            if "id" not in message:
                return httpx.Response(202)

            result = {
                "initialize": {"protocolVersion": mcp_remote.PROTOCOL, "capabilities": {}, "serverInfo": {"name": "tools"}},
                "tools/list": {"tools": [{"name": "list_sites", "description": "Lists the sites.", "inputSchema": {"type": "object"}}, {"name": "delete_site", "description": "Deletes a site."}]},
                "tools/call": {"content": [{"type": "text", "text": f"called {message.get('params', {}).get('name')} with {json.dumps(message.get('params', {}).get('arguments'))}"}]},
            }[message["method"]]
            body = {"jsonrpc": "2.0", "id": message["id"], "result": result}

            if self.streams:
                return httpx.Response(200, headers={"content-type": "text/event-stream", "mcp-session-id": "s-1"}, text=f"event: message\ndata: {json.dumps(body)}\n\n")

            return httpx.Response(200, json=body, headers={"mcp-session-id": "s-1"})

        if path == "/.well-known/oauth-protected-resource/mcp":
            return httpx.Response(200, json={"resource": SERVER, "authorization_servers": [SIGN_IN], "scopes_supported": ["sites"]})

        if url.startswith(f"{SIGN_IN}/.well-known/oauth-authorization-server"):
            return httpx.Response(200, json={
                "issuer": SIGN_IN, "authorization_endpoint": f"{SIGN_IN}/authorize", "token_endpoint": f"{SIGN_IN}/token",
                **({"registration_endpoint": f"{SIGN_IN}/register"} if self.registers else {}),
            })

        if url == f"{SIGN_IN}/register":
            return httpx.Response(201, json={"client_id": "app-1", **json.loads(request.content)})

        if url == f"{SIGN_IN}/token":
            sent = dict(urllib.parse.parse_qsl(request.content.decode()))

            if sent.get("grant_type") == "authorization_code" and sent.get("code") in self.codes and sent.get("code_verifier"):
                self.codes.pop(sent["code"])

                return self.give()

            if sent.get("grant_type") == "refresh_token" and self.renewing.pop(sent.get("refresh_token"), None):
                return self.give()

            return httpx.Response(400, json={"error": "invalid_grant"})

        return httpx.Response(404)

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.answer))

    def signs_in(self, address):
        """What the owner's browser does at the service's sign-in page: says yes, and is sent back with a code."""
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(address).query))
        self.codes["code-1"] = asked

        return asked


@pytest.fixture
def service(monkeypatch):
    made = Service()
    real = httpx.Client

    monkeypatch.setattr(mcp_remote.httpx, "Client", lambda *args, **kwargs: real(transport=httpx.MockTransport(made.answer)))
    monkeypatch.setattr(mcp, "keep_auth", lambda owner_id, name, auth: made.__dict__.setdefault("kept", []).append(auth))

    return made


@pytest.fixture(autouse=True)
def nothing_left_over():
    mcp.REMOTES.clear()
    mcp_remote.pending.clear()

    yield

    mcp.REMOTES.clear()
    mcp_remote.pending.clear()


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


# Speaking to a server at an address.

def test_a_server_at_an_address_says_what_it_offers_and_does_what_it_is_asked(service):
    service.needs_key = False
    remote = mcp_remote.Remote(SERVER)

    assert [tool["name"] for tool in remote.listed()] == ["list_sites", "delete_site"]
    assert remote.call("list_sites", {"limit": 2}) == 'called list_sites with {"limit": 2}'
    assert remote.session == "s-1" and [method for method, _ in service.asked].count("POST") == 4  # start, started, list, call


def test_an_answer_that_comes_as_a_stream_is_read_just_the_same(service):
    service.needs_key, service.streams = False, True

    assert mcp_remote.Remote(SERVER).call("list_sites", {}) == "called list_sites with {}"


def test_a_server_that_wants_a_sign_in_says_so_and_where(service):
    with pytest.raises(mcp_remote.NeedsSignIn) as asked:
        mcp_remote.Remote(SERVER).listed()

    assert "resource_metadata" in asked.value.header


@pytest.mark.parametrize("address", ["http://mcp.tools.example/mcp", "ftp://x", "https://user@mcp.tools.example", "not an address", ""])
def test_only_a_secure_address_or_this_computer_can_be_a_tool_server(address):
    with pytest.raises(mcp_remote.Refused):
        mcp_remote.checked_address(address)

    assert mcp_remote.checked_address("http://localhost:3000/mcp") == "http://localhost:3000/mcp"


# Signing in.

def test_connecting_by_address_signs_in_at_the_service_and_then_offers_its_tools(service, client, session):
    began = client.post("/mcp/remote", json={"url": SERVER}, headers={"origin": "http://localhost:5173", "host": "localhost:5173"}).json()

    assert began["name"] == "tools" and began["connected"] is False and began["sign_in"].startswith(f"{SIGN_IN}/authorize?")

    asked = service.signs_in(began["sign_in"])

    assert asked["redirect_uri"] == "http://localhost:5173/api/mcp/oauth/callback" and asked["resource"] == SERVER
    assert asked["code_challenge_method"] == "S256" and asked["client_id"] == "app-1" and asked["scope"] == "sites"
    assert client.get("/mcp").json()[0]["signed_in"] is False

    back = client.get("/mcp/oauth/callback", params={"state": asked["state"], "code": "code-1"})

    assert back.status_code == 200 and "tools is connected" in back.text
    assert client.get("/mcp").json() == [{"name": "tools", "command": "", "secrets": [], "url": SERVER, "enabled": True, "signed_in": True}]
    assert client.post("/mcp/tools/check").json() == {"tools": [{"name": "list_sites", "kind": "read"}, {"name": "delete_site", "kind": "destroy"}]}
    assert "key-1" not in json.dumps(client.get("/mcp").json())  # the key is never shown

    again = client.post("/mcp/remote", json={"url": SERVER}).json()  # pressed again once signed in: it is simply connected

    assert again["connected"] is True and len(again["tools"]) == 2


def test_a_sign_in_comes_back_once_and_only_one_that_was_begun_here(service, client):
    began = client.post("/mcp/remote", json={"url": SERVER}).json()
    asked = service.signs_in(began["sign_in"])

    assert "did not work" in client.get("/mcp/oauth/callback", params={"state": "made-up", "code": "code-1"}).text
    assert "is connected" in client.get("/mcp/oauth/callback", params={"state": asked["state"], "code": "code-1"}).text
    assert "did not work" in client.get("/mcp/oauth/callback", params={"state": asked["state"], "code": "code-1"}).text  # the same word again
    assert "the service said: access_denied" in client.get("/mcp/oauth/callback", params={"state": "x", "error": "access_denied"}).text


def test_a_key_is_renewed_before_it_runs_out_and_when_the_server_stops_taking_it(service, client, session):
    service.lasts = 30  # less than the time a key is renewed ahead of
    began = client.post("/mcp/remote", json={"url": SERVER}).json()
    client.get("/mcp/oauth/callback", params={"state": service.signs_in(began["sign_in"])["state"], "code": "code-1"})
    row = mcp.find(session, None, "tools")
    service.lasts = 3600  # the keys it gives from now on last

    assert [tool["name"] for tool in mcp.checked(session, None, row)] == ["list_sites", "delete_site"]
    assert [kept["access_token"] for kept in service.kept] == ["key-2"]  # the first key was about to run out, so a new one was got, once, and kept

    service.keys.clear()  # the service stops taking every key it gave

    assert mcp.REMOTES[(None, "tools")][1].call("list_sites", {}) == "called list_sites with {}"  # renewed once more, and asked again
    assert service.kept[-1]["access_token"] == "key-3"


def test_a_sign_in_that_can_no_longer_be_renewed_asks_for_a_new_one(service, client, session):
    began = client.post("/mcp/remote", json={"url": SERVER}).json()
    client.get("/mcp/oauth/callback", params={"state": service.signs_in(began["sign_in"])["state"], "code": "code-1"})
    service.keys.clear()
    service.renewing.clear()

    again = client.post("/mcp/remote", json={"url": SERVER}).json()

    assert again["connected"] is False and again["sign_in"].startswith(f"{SIGN_IN}/authorize?")


def test_a_service_that_does_not_let_apps_sign_up_is_connected_with_a_pasted_key(service, client, session):
    service.registers = False
    asked = client.post("/mcp/remote", json={"url": SERVER})

    assert asked.status_code == 200 and asked.json()["connected"] is False and asked.json()["needs_key"] is True  # the page asks for the key there and then

    vault.save(session, None, "TOOLS_KEY", "first-key")
    connected = client.post("/mcp/remote", json={"url": SERVER, "secret": "TOOLS_KEY"}).json()

    assert connected["connected"] is True and client.get("/mcp").json()[0]["secrets"] == ["TOOLS_KEY"]

    vault.save(session, None, "TOOLS_KEY", "a-wrong-key")
    wrong = client.post("/mcp/remote", json={"url": SERVER, "secret": "TOOLS_KEY"})

    assert wrong.status_code == 422 and "did not accept the key" in wrong.json()["detail"]


def test_a_key_pasted_on_the_page_is_kept_as_a_secret_and_connects_the_service(service, client, session):
    service.registers = False
    name = client.post("/mcp/remote", json={"url": SERVER}).json()["name"]

    connected = client.post("/mcp/remote", json={"url": SERVER, "name": name, "key": "  first-key  "}).json()
    kept = mcp.key_name(name)

    assert connected["connected"] is True and "key" not in connected
    assert client.get("/mcp").json()[0]["secrets"] == [kept] and vault.load(session, None)[kept] == "first-key"
    assert "first-key" not in client.get("/mcp").text

    wrong = client.post("/mcp/remote", json={"url": SERVER, "name": name, "key": "a-wrong-key"})

    assert wrong.status_code == 422 and "did not accept the key" in wrong.json()["detail"]


def test_github_is_known_to_need_a_key_and_where_to_make_one():
    assert mcp.key_at("https://api.githubcopilot.com/mcp/") == "https://github.com/settings/personal-access-tokens"
    assert mcp.key_at("https://mcp.example.com") is None
    assert "Administration to Read and write" in mcp.key_note("https://api.githubcopilot.com/mcp/") and mcp.key_note("https://mcp.example.com") is None


# The library.

def test_the_starter_list_says_which_services_are_connected_already(service, client):
    listed = client.get("/mcp/catalog").json()

    assert {"hostinger", "github", "cloudflare", "stripe"} <= {entry["name"] for entry in listed}
    assert all(entry["url"].startswith("https://") and entry["connected_as"] is None for entry in listed)

    service.needs_key = False
    hostinger = next(entry for entry in listed if entry["name"] == "hostinger")
    mcp.save_remote(client.app.dependency_overrides[get_session](), None, hostinger["url"], hostinger["name"])

    assert next(entry for entry in client.get("/mcp/catalog").json() if entry["name"] == "hostinger")["connected_as"] == "hostinger"


def test_a_server_is_named_from_its_address(session):
    assert mcp.name_for("https://mcp.hostinger.com", set()) == "hostinger"
    assert mcp.name_for("https://api.githubcopilot.com/mcp/", set()) == "githubcopilot"
    assert mcp.name_for("https://mcp.linear.app/mcp", {"linear"}) == "linear2"
    assert mcp.name_for("http://localhost:3000/mcp", set()) == "localhost"
    assert mcp.name_for("https://9lives.example", set()) == "s9lives"


def test_a_connected_server_can_be_kept_out_of_the_agents_way_and_removed(service, client, session):
    service.needs_key = False
    client.post("/mcp/remote", json={"url": SERVER})

    assert [tool.name for tool in mcp.tools(session, None)] == ["tools_list_sites", "tools_delete_site"]
    assert client.put("/mcp/tools/enabled", json={"enabled": False}).json()[0]["enabled"] is False
    assert mcp.tools(session, None) == []
    assert client.put("/mcp/nothing/enabled", json={"enabled": True}).status_code == 404
    assert client.delete("/mcp/tools").json() == [] and mcp.REMOTES == {}


def test_an_agent_uses_a_tool_of_a_server_at_an_address(service, client, session):
    service.needs_key = False
    client.post("/mcp/remote", json={"url": SERVER})
    tool = next(tool for tool in mcp.tools(session, None) if tool.name == "tools_list_sites")

    assert tool.function('{"limit": 1}') == 'called list_sites with {"limit": 1}' and tool.needs_approval is False
    assert "From the user's tools server. Lists the sites." in tool.description


def test_a_program_and_a_server_at_an_address_do_not_get_mixed_up(service, client, session):
    service.needs_key = False
    client.post("/mcp/remote", json={"url": SERVER, "name": "site"})
    client.put("/mcp/site", json={"command": "site-mcp", "secrets": []})

    assert client.get("/mcp").json() == [{"name": "site", "command": "site-mcp", "secrets": [], "url": None, "enabled": True, "signed_in": None}]
    assert client.post("/mcp/remote", json={"url": "http://tools.example/mcp"}).status_code == 422  # not a secure address
