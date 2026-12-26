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

    assert shown.json() == {"language": "zz", "installed": True, "missing": []}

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

    assert client.put(f"/projects/{project.id}/intel/file", json={"path": "a.mm", "text": "x"}).json() == {"language": "none", "installed": False, "missing": ["none"]}
    assert client.put(f"/projects/{project.id}/intel/file", json={"path": "notes.txt", "text": "x"}).json() == {"language": None, "installed": False, "missing": []}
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


# ---- finding your way around, completion, rename and formatting, with the real servers ----

def at(text, find, into=0):
    """Where a word is in a text, as the protocol counts it."""
    before = text[: text.index(find) + into]

    return {"line": before.count("\n"), "character": len(before) - before.rfind("\n") - 1}


@pytest.mark.skipif(not shutil.which("pyright-langserver", path=REAL), reason="the Python language server is not on this computer")
def test_the_real_python_server_answers_what_the_editor_asks(tmp_path, monkeypatch):
    monkeypatch.setattr(intel, "found", lambda language: shutil.which(language["program"], path=REAL) if language["id"] == "python" else None)
    folder = tmp_path / "proj"
    folder.mkdir()
    (folder / "config.py").write_text("PORT = 8000\n\n\ndef start(port: int) -> str:\n    \"\"\"Starts it.\"\"\"\n    return str(port)\n", encoding="utf-8")
    main = "from config import PORT, start\n\nprint(start(PORT))\npri\nstart(\n"
    (folder / "main.py").write_text(main, encoding="utf-8")
    project = type("Project", (), {"id": "real-python-2", "path": str(folder)})()

    try:
        intel.show(project, "main.py", main)
        intel.show(project, "config.py", (folder / "config.py").read_text())
        wait_for(lambda: intel.problems(project), 40)

        hover = intel.ask(project, "main.py", "textDocument/hover", {"position": at(main, "start(PORT)", 2)})
        where = intel.ask(project, "main.py", "textDocument/definition", {"position": at(main, "start(PORT)", 2)})
        uses = intel.ask(project, "main.py", "textDocument/references", {"position": at(main, "PORT))", 1), "context": {"includeDeclaration": True}})
        offered = intel.ask(project, "main.py", "textDocument/completion", {"position": at(main, "pri\n", 3)})
        takes = intel.ask(project, "main.py", "textDocument/signatureHelp", {"position": at(main, "start(\n", 6)})
        outline = intel.ask(project, "config.py", "textDocument/documentSymbol", {})
        renamed = intel.ask(project, "main.py", "textDocument/rename", {"position": at(main, "PORT))", 1), "newName": "LISTEN_PORT"})

        assert "start" in json_of(hover) and "Starts it." in json_of(hover)
        assert where[0]["path"] == "config.py" and where[0]["range"]["start"]["line"] == 3
        assert sorted({item["path"] for item in uses}) == ["config.py", "main.py"]
        assert "print" in [item["label"] for item in (offered["items"] if isinstance(offered, dict) else offered)]
        assert "port: int" in takes["signatures"][0]["label"]
        assert [item["name"] for item in outline] == ["PORT", "start"]
        assert sorted(item["path"] for item in renamed["files"]) == ["config.py", "main.py"]

        assert intel.apply(project, renamed["files"]) == [item["path"] for item in renamed["files"]]
    finally:
        intel.stop_all()

    assert (folder / "config.py").read_text().startswith("LISTEN_PORT = 8000\n")
    assert (folder / "main.py").read_text() == main.replace("PORT", "LISTEN_PORT")


def json_of(value):
    import json

    return json.dumps(value)


@pytest.mark.skipif(not shutil.which("ruff"), reason="Ruff is not on this computer")
def test_the_real_formatter_formats_python_and_offers_a_fix_for_what_it_finds(tmp_path, monkeypatch):
    monkeypatch.setattr(intel, "found", lambda language: shutil.which("ruff") if language["id"] == "ruff" else None)
    folder = tmp_path / "proj"
    folder.mkdir()
    messy = "import os\nx   =  [1,2,\n  3]\n"
    project = type("Project", (), {"id": "real-ruff", "path": str(folder)})()

    try:
        assert intel.show(project, "a.py", messy) == {"language": "python", "installed": True, "missing": ["python"]}
        found = wait_for(lambda: intel.problems(project), 30)
        edits = intel.ask(project, "a.py", "textDocument/formatting", {"options": {"tabSize": 4, "insertSpaces": True}})
        fixes = intel.ask(project, "a.py", "textDocument/codeAction", {"range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 9}}, "context": {"diagnostics": []}})
    finally:
        intel.stop_all()

    assert found and all(item["source"].lower() == "ruff" for item in found)
    assert intel.changed(messy, edits) == "import os\n\nx = [1, 2, 3]\n"
    assert any("import" in str(fix.get("title")).lower() or "fix" in str(fix.get("title")).lower() for fix in fixes)


def test_changes_to_files_are_all_made_or_none_and_never_to_a_locked_file_or_outside_the_project(project, tmp_path):
    from app.runtime import locks

    root = __import__("pathlib").Path(project.path)
    (root / "a.zz").write_text("one two\r\nthree\r\n", encoding="utf-8", newline="")
    (root / "b.zz").write_text("two\n", encoding="utf-8")
    edit = lambda line, start, end, new: {"range": {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}}, "newText": new}

    assert intel.changed("one two\nthree\n", [edit(0, 0, 3, "1"), edit(0, 4, 7, "2"), edit(1, 5, 5, "!")]) == "1 2\nthree!\n"

    locks.put(project.path, ["b.zz"])

    with pytest.raises(intel.Refused, match="locked by the owner"):
        intel.apply(project, [{"path": "a.zz", "edits": [edit(0, 4, 7, "2")]}, {"path": "b.zz", "edits": [edit(0, 0, 3, "2")]}])

    assert (root / "a.zz").read_bytes() == b"one two\r\nthree\r\n"  # nothing was done, not even to the file that could have been

    locks.put(project.path, [])
    intel.apply(project, [{"path": "a.zz", "edits": [edit(0, 4, 7, "2")]}, {"path": "b.zz", "edits": [edit(0, 0, 3, "2")]}])

    assert (root / "a.zz").read_bytes() == b"one 2\r\nthree\r\n" and (root / "b.zz").read_text() == "2\n"  # and its own line endings are kept

    with pytest.raises(intel.Refused, match="not in the project"):
        intel.apply(project, [{"path": "../x.zz", "edits": []}])

    with pytest.raises(intel.Refused, match="not something that can be asked"):
        intel.ask(project, "a.zz", "workspace/executeCommand", {})


# ---- the same understanding, for agents ----

@pytest.mark.skipif(not shutil.which("pyright-langserver", path=REAL), reason="the Python language server is not on this computer")
def test_an_agent_checks_a_file_finds_a_definition_and_uses_and_renames_across_files(tmp_path, monkeypatch, session):
    from app.persistence.models import Project
    from app.runtime.loop import check_arguments

    monkeypatch.setattr(intel, "found", lambda language: shutil.which(language["program"], path=REAL) if language["id"] == "python" else None)
    place = tmp_path / "app" / "workspace"
    place.mkdir(parents=True)
    monkeypatch.setattr(file_tools, "WORKSPACE", place)
    monkeypatch.setattr(folders, "APP", place.parent)
    folder = tmp_path / "proj"
    folder.mkdir()
    (folder / "config.py").write_text("PORT = 8000\n", encoding="utf-8")
    (folder / "main.py").write_text("from config import PORT\n\nprint(PORT)\nprint(PROT)\n", encoding="utf-8")
    (folder / "notes.txt").write_text("x\n", encoding="utf-8")
    project = projects.open_folder(session, None, str(folder))
    tools = {tool.name: tool for tool in intel.agent_tools(session.get_bind(), project.id)}

    try:
        problems = tools["code_problems"].function(path="main.py")
        defined = tools["find_definition"].function(path="main.py", line=3, name="PORT")
        uses = tools["find_uses"].function(path="main.py", line=3, name="PORT")
        renamed = tools["rename_symbol"].function(path="main.py", line=3, name="PORT", new_name="LISTEN_PORT")
        wrong_line = tools["find_uses"].function(path="main.py", line=2, name="PORT")
        no_server = tools["code_problems"].function(path="notes.txt")
    finally:
        intel.stop_all()

    assert 'main.py:4:7 error: "PROT" is not defined' in problems and "main.py:3" not in problems
    assert defined.startswith("config.py:1  PORT = 8000")
    assert "config.py:1" in uses and "main.py:1" in uses and "main.py:3  print(PORT)" in uses
    assert renamed.startswith("Renamed PORT to LISTEN_PORT in 2 files")
    assert (folder / "config.py").read_text() == "LISTEN_PORT = 8000\n" and "print(LISTEN_PORT)\nprint(PROT)" in (folder / "main.py").read_text()
    assert wrong_line.startswith("Error: PORT is not on line 2") and "No language server here understands notes.txt" in no_server
    assert check_arguments(tools["code_problems"], {}) is None and [tools[name].permission for name in ("code_problems", "rename_symbol")] == ["read_file", "write_file"]


def test_agents_are_given_these_tools_only_where_a_language_server_is_on_this_computer(project, monkeypatch):
    assert intel.in_use(project) is True

    monkeypatch.setattr(intel, "found", lambda language: None)

    assert intel.in_use(project) is False
    assert "code_problems" in intel.AGENT_NOTE and "before you say a piece of work is done" in intel.AGENT_NOTE.lower()


def test_a_server_that_asks_for_a_short_name_is_given_what_is_kept_under_the_longer_ones_too():
    settings = {"python": {"pythonPath": "/p/python"}, "python.analysis": {"typeCheckingMode": "off", "diagnosticSeverityOverrides": {"reportUndefinedVariable": "error"}}, "other": {"x": 1}}

    # Pyright asks for "python" and looks inside it for "analysis". Answered with only what is under "python", it never saw its own settings
    assert intel.section_of(settings, "python") == {"pythonPath": "/p/python", "analysis": {"typeCheckingMode": "off", "diagnosticSeverityOverrides": {"reportUndefinedVariable": "error"}}}
    assert intel.section_of(settings, "python.analysis")["typeCheckingMode"] == "off"
    assert intel.section_of(settings, "pyright") == {} and intel.section_of(settings, "") == {}


def test_type_checking_is_off_unless_the_owner_turns_it_up_and_a_change_is_told_to_servers_that_are_running(monkeypatch):
    from app.runtime import code_settings

    python = next(language for language in intel.LANGUAGES if language["id"] == "python")
    told = []
    server = type("Stand", (), {"language": python, "made": {"python": "/p/python"}, "settings": {}, "tell": lambda self, method, params: told.append((method, params))})()
    monkeypatch.setattr(intel, "running", {("p", "python"): server})
    monkeypatch.setattr(intel, "chosen", {"type_checking": "off"})

    assert code_settings.DEFAULTS["type_checking"] == "off"

    intel.choose({"type_checking": "standard", "theme": "vs"})

    assert told[-1][0] == "workspace/didChangeConfiguration" and told[-1][1]["settings"]["python.analysis"]["typeCheckingMode"] == "standard"
    assert server.settings["python.analysis"]["diagnosticSeverityOverrides"] == {"reportUndefinedVariable": "error"}  # a name that does not exist is an error whatever is chosen

    intel.choose({"type_checking": "standard"})

    assert len(told) == 1  # nothing changed, so nothing is said again
