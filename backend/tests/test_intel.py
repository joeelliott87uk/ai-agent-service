"""Code intelligence: language servers run for a project, and what they say is wrong with the code."""
import shutil
import sys

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.runtime import folders, intel, projects, terminals
from app.tools import file_tools
from main import app
from tests.test_servers import wait_for

# A stand-in language server that speaks the real protocol: it asks for its settings, and says a file is wrong on
# every line that holds the word "wrong", in whatever text it was last sent.
STAND_IN = r'''
import json, sys
def send(message):
    body = json.dumps(message).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body); sys.stdout.buffer.flush()
def read():
    length = 0
    while True:
        line = sys.stdin.buffer.readline()
        if not line: sys.exit(0)
        if line in (b"\r\n", b"\n"): break
        if line.lower().startswith(b"content-length:"): length = int(line.split(b":")[1])
    return json.loads(sys.stdin.buffer.read(length))
settings = {}
while True:
    m = read()
    method = m.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"capabilities": {"textDocumentSync": 1}}})
    elif method == "initialized":
        send({"jsonrpc": "2.0", "id": 900, "method": "workspace/configuration", "params": {"items": [{"section": "standin"}]}})
    elif m.get("id") == 900:
        settings = m["result"][0]
    elif method in ("textDocument/didOpen", "textDocument/didChange"):
        doc = m["params"]["textDocument"]
        text = doc["text"] if method.endswith("didOpen") else m["params"]["contentChanges"][0]["text"]
        found = [{"range": {"start": {"line": n, "character": line.index("wrong")}, "end": {"line": n, "character": line.index("wrong") + 5}}, "severity": 2 if "maybe" in line else 1, "message": "This is wrong. python=" + str(settings.get("python")), "source": "standin", "code": "W1"} for n, line in enumerate(text.split("\n")) if "wrong" in line]
        send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {"uri": doc["uri"], "diagnostics": found}})
    elif method == "textDocument/didClose":
        send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {"uri": m["params"]["textDocument"]["uri"], "diagnostics": []}})
'''


@pytest.fixture
def project(tmp_path, monkeypatch, session):
    place = tmp_path / "app" / "workspace"
    place.mkdir(parents=True)
    monkeypatch.setattr(file_tools, "WORKSPACE", place)
    monkeypatch.setattr(folders, "APP", place.parent)
    folder = tmp_path / "work" / "site"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "app.zz").write_text("fine\n", encoding="utf-8")
    script = tmp_path / "server.py"
    script.write_text(STAND_IN, encoding="utf-8")
    language = {"id": "zz", "title": "Zed", "files": {".zz": "zed"}, "program": sys.executable, "words": [str(script)], "install": "echo installing zed", "settings": {"standin": {"python": "{python}"}}}
    monkeypatch.setattr(intel, "LANGUAGES", [language, {"id": "none", "title": "Missing", "files": {".mm": "mm"}, "program": "no-such-language-server-anywhere", "words": []}])
    app.dependency_overrides[get_session] = lambda: session

    yield projects.open_folder(session, None, str(folder))

    intel.stop_all()
    terminals.close_all()
    app.dependency_overrides.clear()


def test_what_is_wrong_with_the_text_in_the_editor_is_reported_with_where_and_why(project):
    client = TestClient(app)

    shown = client.put(f"/projects/{project.id}/intel/file", json={"path": "src/app.zz", "text": "fine\n  this is wrong\nmaybe wrong too\n"})

    assert shown.json() == {"language": "zz", "installed": True}

    found = wait_for(lambda: client.get(f"/projects/{project.id}/intel").json()["problems"])

    assert [(item["path"], item["line"], item["column"], item["end_column"], item["kind"], item["source"], item["code"]) for item in found] == [("src/app.zz", 2, 11, 16, "error", "standin", "W1"), ("src/app.zz", 3, 7, 12, "warning", "standin", "W1")]
    assert found[0]["message"].startswith("This is wrong. python=") and "{python}" not in found[0]["message"]  # it was given the project's own Python


def test_the_report_follows_the_text_as_it_is_typed_and_goes_when_the_file_is_closed(project):
    client = TestClient(app)
    client.put(f"/projects/{project.id}/intel/file", json={"path": "src/app.zz", "text": "wrong\n"})
    wait_for(lambda: intel.problems(project))

    client.put(f"/projects/{project.id}/intel/file", json={"path": "src/app.zz", "text": "right\n"})  # not saved: the file on disk still says otherwise

    assert wait_for(lambda: intel.problems(project) == [])
    assert len(intel.running) == 1  # the same server, told of the change

    client.put(f"/projects/{project.id}/intel/file", json={"path": "src/app.zz", "text": "wrong again\n"})
    wait_for(lambda: intel.problems(project))

    assert client.delete(f"/projects/{project.id}/intel/file", params={"path": "src/app.zz"}).status_code == 204
    assert wait_for(lambda: intel.problems(project) == [])


def test_a_language_whose_server_is_not_here_says_so_and_can_be_installed_and_other_files_are_left_alone(project):
    client = TestClient(app)

    assert client.put(f"/projects/{project.id}/intel/file", json={"path": "a.mm", "text": "x"}).json() == {"language": "none", "installed": False}
    assert client.put(f"/projects/{project.id}/intel/file", json={"path": "notes.txt", "text": "x"}).json() == {"language": None, "installed": False}
    assert client.put(f"/projects/{project.id}/intel/file", json={"path": "../outside.zz", "text": "x"}).status_code == 422

    listed = {language["id"]: language for language in client.get(f"/projects/{project.id}/intel").json()["languages"]}

    assert listed["zz"]["installed"] is True and listed["none"]["installed"] is False and listed["zz"]["endings"] == [".zz"]

    made = client.post(f"/projects/{project.id}/intel/install", json={"language": "zz"})

    assert made.status_code == 201 and made.json()["terminal"]["name"] == "Install Zed"
    assert client.post(f"/projects/{project.id}/intel/install", json={"language": "none"}).status_code == 422
    assert client.put(f"/projects/{project.id}/intel/file", json={"path": "a.zz", "text": "x"}, headers={"origin": "https://elsewhere.example"}).status_code == 403


def test_a_server_nobody_has_used_for_a_while_is_stopped_and_started_again_when_wanted(project, monkeypatch):
    intel.show(project, "src/app.zz", "wrong\n")
    first = next(iter(intel.running.values()))
    wait_for(lambda: intel.problems(project))

    first.used -= intel.IDLE_SECONDS + 1
    intel.tidy()

    assert intel.running == {} and first.process.wait(5) is not None

    intel.show(project, "src/app.zz", "wrong\n")

    assert wait_for(lambda: intel.problems(project)) and next(iter(intel.running.values())) is not first


def test_the_owner_adds_a_language_of_their_own(monkeypatch):
    monkeypatch.setenv(intel.EXTRA, "Go=.go=gopls serve; Bad entry")

    language, kind = intel.language_of("cmd/main.go")

    assert (language["title"], language["program"], language["words"], kind) == ("Go", "gopls", ["serve"], "go")
    assert intel.language_of("README.md") == (None, None) and intel.language_of("a/B.PY")[1] == "python"


# ---- with the real servers, where they are on this computer ----

REAL = "/tmp/lsp/node_modules/.bin"


@pytest.mark.skipif(not shutil.which("pyright-langserver", path=REAL), reason="the Python language server is not on this computer")
def test_the_real_python_server_finds_a_missing_package_and_a_wrong_name(tmp_path, monkeypatch, session):
    monkeypatch.setattr(intel, "found", lambda language: shutil.which(language["program"], path=REAL))
    folder = tmp_path / "proj"
    folder.mkdir()
    (folder / "config.py").write_text("PORT = 8000\n", encoding="utf-8")
    project = type("Project", (), {"id": "real-python", "path": str(folder)})()

    try:
        intel.show(project, "main.py", "from config import PORT\nimport not_a_real_package_xyz\nprint(PROT)\n")
        found = wait_for(lambda: len(intel.problems(project)) >= 2 and intel.problems(project), 40)
    finally:
        intel.stop_all()

    said = {(item["line"], item["kind"]): item["message"] for item in found}

    assert "not_a_real_package_xyz" in (said.get((2, "error")) or said.get((2, "warning")))
    assert '"PROT" is not defined' in said[(3, "error")]


@pytest.mark.skipif(not shutil.which("typescript-language-server", path=REAL), reason="the TypeScript language server is not on this computer")
def test_the_real_typescript_server_finds_a_wrong_type(tmp_path, monkeypatch):
    monkeypatch.setattr(intel, "found", lambda language: shutil.which(language["program"], path=REAL))
    monkeypatch.setenv("PATH", REAL + ":" + __import__("os").environ["PATH"])
    folder = tmp_path / "proj"
    folder.mkdir()
    project = type("Project", (), {"id": "real-ts", "path": str(folder)})()

    try:
        intel.show(project, "main.ts", "const port: number = 'eight thousand';\n")
        found = wait_for(lambda: intel.problems(project), 40)
    finally:
        intel.stop_all()

    assert found[0]["line"] == 1 and found[0]["kind"] == "error" and "not assignable to type 'number'" in found[0]["message"]


def test_what_a_language_needs_found_is_looked_for_in_the_project_first_then_beside_its_server(tmp_path):
    project, tools = tmp_path / "proj", tmp_path / "tools"
    (project / "frontend" / "node_modules" / "typescript" / "lib").mkdir(parents=True)
    (project / "frontend" / "node_modules" / "typescript" / "lib" / "tsserver.js").write_text("", encoding="utf-8")
    (tools / "bin").mkdir(parents=True)
    (tools / "typescript" / "lib").mkdir(parents=True)
    (tools / "typescript" / "lib" / "tsserver.js").write_text("", encoding="utf-8")
    language = {"finds": {"typescript": ["node_modules/typescript/lib/tsserver.js", "*/node_modules/typescript/lib/tsserver.js", "{beside}/../typescript/lib/tsserver.js"]}}

    assert intel.located(language, project, tools / "bin" / "server") == {"typescript": str(project / "frontend" / "node_modules" / "typescript" / "lib" / "tsserver.js")}
    assert intel.located(language, tmp_path / "empty", tools / "bin" / "server") == {"typescript": str(tools / "typescript" / "lib" / "tsserver.js")}
    assert intel.located(language, tmp_path / "empty", tmp_path / "nowhere" / "server") == {}
    assert intel.without_unfilled({"tsserver": {"path": "{typescript}"}, "kept": {"a": 1}}) == {"kept": {"a": 1}}
