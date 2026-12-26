"""Requests as files, sent for real to a small server made for each test."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Project
from app.runtime import api_requests, servers
from main import app


class Echo(BaseHTTPRequestHandler):
    def answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        sent = self.rfile.read(length).decode() if length else ""

        if self.path == "/openapi.json":
            body = json.dumps({"paths": {"/users": {"post": {"summary": "Add a user", "requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/User"}}}}}, "get": {}}}, "components": {"schemas": {"User": {"type": "object", "properties": {"name": {"type": "string"}, "age": {"type": "integer"}, "tags": {"type": "array", "items": {"type": "string"}}}}}}})
        elif self.path.startswith("/image"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(b"\x89PNG....")
            return
        elif self.path.startswith("/upload"):
            body = json.dumps({"type": self.headers.get("Content-Type").split(";")[0], "has": ["notes.txt" in sent, "hello from a file" in sent, 'name="title"' in sent, "Spring" in sent]})
        else:
            body = json.dumps({"method": self.command, "path": self.path, "key": self.headers.get("X-Key"), "type": self.headers.get("Content-Type"), "sent": sent, "items": [{"id": 7}]})

        self.send_response(404 if self.path.startswith("/missing") else 200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body.encode())

    do_GET = do_POST = do_PUT = do_DELETE = answer

    def log_message(self, *args):
        pass


@pytest.fixture
def there():
    server = HTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    yield f"http://127.0.0.1:{server.server_port}"

    server.shutdown()


@pytest.fixture
def project(tmp_path, session):
    folder = tmp_path / "shop"
    folder.mkdir()
    (folder / ".gitignore").write_text(".venv/\n", encoding="utf-8")

    row = Project(name="shop", path=str(folder))
    session.add(row)
    session.commit()

    return row


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


def test_a_request_is_kept_as_a_small_file_in_the_project_by_collection(client, project, tmp_path):
    request = {"method": "post", "url": "{{base}}/users", "headers": [{"name": "X-Key", "value": "{{key}}"}, {"name": " ", "value": "dropped"}], "body": {"kind": "json", "text": "{}"}, "checks": [{"kind": "status", "value": "200"}, {"kind": "made up"}], "extra": "dropped"}
    saved = client.put(f"/projects/{project.id}/requests", json={"path": "users/Add a user", "request": request}).json()

    assert saved["requests"] == [{"path": "users/Add a user", "collection": "users", "name": "Add a user", "method": "POST", "url": "{{base}}/users"}]

    kept = json.loads((tmp_path / "shop" / "api-requests" / "users" / "Add a user.json").read_text())

    assert kept == {"method": "POST", "url": "{{base}}/users", "query": [], "headers": [{"name": "X-Key", "value": "{{key}}", "on": True}], "body": {"kind": "json", "text": "{}"}, "checks": [{"kind": "status", "path": "", "value": "200"}]}
    assert client.post(f"/projects/{project.id}/requests/read", json={"path": "users/Add a user"}).json() == kept

    assert client.post(f"/projects/{project.id}/requests/remove", json={"path": "users/Add a user"}).json()["requests"] == []
    assert not (tmp_path / "shop" / "api-requests" / "users").exists()  # an empty collection goes with its last request
    assert client.post(f"/projects/{project.id}/requests/read", json={"path": "users/Add a user"}).status_code == 404


@pytest.mark.parametrize("path", ["../../outside", "a/../../b", "/etc/passwd", "environments", "private", "a/b/c/d", "bad:name", ".hidden"])
def test_a_request_cannot_be_kept_outside_its_folder_or_over_the_folders_own_files(client, project, tmp_path, path):
    answer = client.put(f"/projects/{project.id}/requests", json={"path": path, "request": {"url": "http://x"}})

    assert answer.status_code == 422
    assert not (tmp_path / "outside.json").exists() and not list((tmp_path / "shop").rglob("private.json"))


def test_private_values_are_kept_in_a_file_git_leaves_out_and_are_never_shown(client, project, tmp_path):
    saved = client.put(f"/projects/{project.id}/requests/environments", json={"environments": {"Local": {"base": {"value": "http://localhost:8000"}, "key": {"value": "s3cret-key", "private": True}}}}).json()

    assert saved["environments"] == {"Local": {"base": {"value": "http://localhost:8000", "private": False}, "key": {"value": "***", "private": True}}}
    assert "s3cret-key" not in client.get(f"/projects/{project.id}/requests").text

    folder = tmp_path / "shop"

    assert json.loads((folder / "api-requests" / "environments.json").read_text()) == {"Local": {"base": "http://localhost:8000"}}
    assert json.loads((folder / "api-requests" / "private.json").read_text()) == {"Local": {"key": "s3cret-key"}}
    assert (folder / ".gitignore").read_text() == ".venv/\napi-requests/private.json\n"

    # Sent back as it was shown, the value kept is the one there was, and git is not told twice
    client.put(f"/projects/{project.id}/requests/environments", json={"environments": {"Local": {"base": {"value": "http://localhost:9000"}, "key": {"value": "***", "private": True}}}})

    assert json.loads((folder / "api-requests" / "private.json").read_text()) == {"Local": {"key": "s3cret-key"}}
    assert (folder / ".gitignore").read_text().count("private.json") == 1
    assert client.put(f"/projects/{project.id}/requests/environments", json={"environments": {"Local": {"bad name": {"value": "x"}}}}).status_code == 422


def test_a_request_is_sent_with_its_values_filled_in_and_its_checks_say_how_they_went(client, project, there):
    client.put(f"/projects/{project.id}/requests/environments", json={"environments": {"Local": {"base": {"value": there}, "key": {"value": "s3cret-key", "private": True}}}})
    request = {
        "method": "POST", "url": "{{base}}/users", "query": [{"name": "page", "value": "2"}, {"name": "off", "value": "x", "on": False}], "headers": [{"name": "X-Key", "value": "{{ key }}"}],
        "body": {"kind": "json", "text": '{"name": "Ailsa"}'},
        "checks": [{"kind": "status", "value": "200"}, {"kind": "json", "path": "items.0.id", "value": "7"}, {"kind": "json", "path": "items.3.id", "value": "7"}, {"kind": "contains", "value": "Ailsa"}, {"kind": "time", "value": "5000"}, {"kind": "status", "value": "201"}],
    }
    answer = client.post(f"/projects/{project.id}/requests/send", json={"request": request, "environment": "Local"}).json()
    got = json.loads(answer["body"])

    assert (answer["status"], answer["reason"], answer["binary"], answer["cut"]) == (200, "OK", False, False) and answer["kind"] == "application/json" and answer["size"] == len(answer["body"])
    assert got == {"method": "POST", "path": "/users?page=2", "key": "s3cret-key", "type": "application/json", "sent": '{"name": "Ailsa"}', "items": [{"id": 7}]}
    assert [(check["held"], check["found"]) for check in answer["checks"]] == [(True, "it was 200"), (True, "it was 7"), (False, "there is no items.3.id"), (True, "the text is there"), (True, f"it took {answer['ms']} ms"), (False, "it was 200")]


def test_what_cannot_be_sent_is_refused_with_why(client, project, there):
    send = lambda request, environment=None: client.post(f"/projects/{project.id}/requests/send", json={"request": request, "environment": environment})

    assert send({"url": "{{base}}/users"}).json()["detail"] == "base has no value in any environment: choose one."
    assert "has to start with http" in send({"url": "ftp://x"}).json()["detail"]
    assert "The body is not JSON" in send({"method": "POST", "url": there, "body": {"kind": "json", "text": "{nope"}}).json()["detail"]
    assert "Is the server running at that address?" in send({"url": "http://127.0.0.1:9/"}).json()["detail"]

    missing = send({"url": f"{there}/missing"}).json()
    image = send({"url": f"{there}/image"}).json()

    assert missing["status"] == 404  # an answer that says no is still an answer
    assert image["binary"] is True and image["body"] == "" and image["size"] == 8


def test_a_form_body_is_sent_as_a_form(client, project, there):
    answer = client.post(f"/projects/{project.id}/requests/send", json={"request": {"method": "PUT", "url": f"{there}/login", "body": {"kind": "form", "text": "user=joe\npass=x\n"}}}).json()

    assert json.loads(answer["body"])["sent"] == "user=joe&pass=x" and json.loads(answer["body"])["type"] == "application/x-www-form-urlencoded"


def test_a_running_server_that_describes_itself_has_its_routes_listed_ready_to_send(client, project, there, monkeypatch):
    monkeypatch.setattr(servers, "listing", lambda project: [{"name": "FastAPI", "address": there}, {"name": "Vite", "address": None}])

    found = client.get(f"/projects/{project.id}/requests/routes").json()

    assert [(route["server"], route["method"], route["path"], route["about"]) for route in found] == [("FastAPI", "POST", "/users", "Add a user"), ("FastAPI", "GET", "/users", "")]
    assert found[0]["request"]["url"] == f"{there}/users" and json.loads(found[0]["request"]["body"]["text"]) == {"name": "", "age": 0, "tags": [""]}
    assert found[1]["request"]["body"] == {"kind": "none", "text": ""}


def test_an_agent_sends_only_what_is_saved_and_the_owner_is_asked_first(client, project, session, there):
    tools = {tool.name: tool for tool in api_requests.agent_tools(session.get_bind(), project.id)}

    assert tools["saved_requests"].function() == "No requests are saved in this project yet."

    client.put(f"/projects/{project.id}/requests/environments", json={"environments": {"Local": {"base": {"value": there}}}})
    client.put(f"/projects/{project.id}/requests", json={"path": "users/list", "request": {"url": "{{base}}/users", "checks": [{"kind": "status", "value": "200"}, {"kind": "json", "path": "items.0.id", "value": "8"}]}})

    assert tools["saved_requests"].function() == "users/list: GET {{base}}/users\nEnvironments: Local"
    assert tools["send_request"].needs_approval is True and tools["saved_requests"].needs_approval is False

    told = tools["send_request"].function(request="users/list", environment="Local")

    assert told.startswith("200 OK in ") and "Check held: status 200 (it was 200)" in told and "Check FAILED: json items.0.id 8 (it was 7)" in told and '"path": "/users"' in told
    assert tools["send_request"].function(request="users/nothing").startswith("Error: Request not found")
    assert tools["send_request"].function(request="../../etc/passwd").startswith("Error: Name a request")


def test_a_form_can_carry_files_of_the_project_and_only_of_the_project(client, project, there, tmp_path):
    (tmp_path / "shop" / "notes.txt").write_text("hello from a file", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("not yours", encoding="utf-8")
    send = lambda text: client.post(f"/projects/{project.id}/requests/send", json={"request": {"method": "POST", "url": f"{there}/upload", "body": {"kind": "multipart", "text": text}}})

    assert json.loads(send("title=Spring\nfile=@notes.txt\n").json()["body"]) == {"type": "multipart/form-data", "has": [True, True, True, True]}
    assert send("file=@../outside.txt").json()["detail"] == "../outside.txt is not a file in this project."
    assert "nothing in it" in send("\n").json()["detail"]


def test_every_saved_request_or_one_collection_is_sent_in_one_go(client, project, there):
    client.put(f"/projects/{project.id}/requests/environments", json={"environments": {"Local": {"base": {"value": there}}}})
    client.put(f"/projects/{project.id}/requests", json={"path": "users/list", "request": {"url": "{{base}}/users", "checks": [{"kind": "status", "value": "200"}]}})
    client.put(f"/projects/{project.id}/requests", json={"path": "users/missing", "request": {"url": "{{base}}/missing", "checks": [{"kind": "status", "value": "200"}]}})
    client.put(f"/projects/{project.id}/requests", json={"path": "health", "request": {"url": "{{nowhere}}/health"}})

    everything = client.post(f"/projects/{project.id}/requests/run", json={"environment": "Local"}).json()

    assert [(result["path"], result["status"], result["failed"], result["error"]) for result in everything] == [
        ("health", None, [], "nowhere has no value in Local."), ("users/list", 200, [], ""), ("users/missing", 404, ["status 200: it was 404"], ""),
    ]
    assert [result["path"] for result in client.post(f"/projects/{project.id}/requests/run", json={"collection": "users", "environment": "Local"}).json()] == ["users/list", "users/missing"]


def test_a_postman_collection_is_brought_in_as_files_with_its_folders_and_its_values(client, project, tmp_path):
    collection = {
        "info": {"name": "Shop API: v2"}, "variable": [{"key": "base", "value": "http://localhost:8000"}],
        "item": [
            {"name": "Health", "request": {"method": "GET", "url": "{{base}}/health"}},
            {"name": "Users", "item": [
                {"name": "Add a user?", "request": {
                    "method": "POST", "header": [{"key": "X-Key", "value": "{{key}}"}, {"key": "Old", "value": "1", "disabled": True}],
                    "url": {"raw": "{{base}}/users?page=2", "query": [{"key": "page", "value": "2"}]}, "body": {"mode": "raw", "raw": '{"name": "Ailsa"}', "options": {"raw": {"language": "json"}}},
                    "auth": {"type": "bearer", "bearer": [{"key": "token", "value": "{{token}}"}]},
                }},
                {"name": "Deep", "item": [{"name": "Login", "request": {"method": "POST", "url": "{{base}}/login", "body": {"mode": "urlencoded", "urlencoded": [{"key": "user", "value": "joe"}]}}}]},
            ]},
        ],
    }
    brought = client.post(f"/projects/{project.id}/requests/import", json={"text": json.dumps(collection)}).json()

    assert brought["made"] == 3 and [request["path"] for request in brought["requests"]] == ["Shop API v2/Health", "Shop API v2/Users/Add a user", "Shop API v2/Users - Deep/Login"]
    assert brought["environments"] == {"Shop API v2": {"base": {"value": "http://localhost:8000", "private": False}}}

    added = client.post(f"/projects/{project.id}/requests/read", json={"path": "Shop API v2/Users/Add a user"}).json()

    assert added == {
        "method": "POST", "url": "{{base}}/users", "query": [{"name": "page", "value": "2", "on": True}], "body": {"kind": "json", "text": '{"name": "Ailsa"}'}, "checks": [],
        "headers": [{"name": "X-Key", "value": "{{key}}", "on": True}, {"name": "Old", "value": "1", "on": False}, {"name": "Authorization", "value": "Bearer {{token}}", "on": True}],
    }
    assert client.post(f"/projects/{project.id}/requests/read", json={"path": "Shop API v2/Users - Deep/Login"}).json()["body"] == {"kind": "form", "text": "user=joe"}

    # Brought in again, nothing is written over
    assert client.post(f"/projects/{project.id}/requests/import", json={"text": json.dumps(collection)}).json()["made"] == 3
    assert (tmp_path / "shop" / "api-requests" / "Shop API v2" / "Health (2).json").is_file()

    assert "not a Postman collection" in client.post(f"/projects/{project.id}/requests/import", json={"text": "{}"}).json()["detail"]
    assert "no requests in it" in client.post(f"/projects/{project.id}/requests/import", json={"text": json.dumps({"info": {"name": "x"}, "item": []})}).json()["detail"]
