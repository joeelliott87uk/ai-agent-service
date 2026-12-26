"""The debugger, against the real debugpy running real programs."""
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Project
from app.runtime import debug, terminals, test_tree
from main import app

pytest.importorskip("debugpy")

SUMS = '''def total(prices):
    result = 0

    for price in prices:
        result += price

    return result


basket = [2, 3, 5]
print("starting")
answer = total(basket)
print("the answer is", answer)
'''

BROKEN = '''rows = {"a": 1}
print(rows["b"])
'''


@pytest.fixture(autouse=True)
def nothing_left_running(monkeypatch):
    monkeypatch.setattr(debug, "own_python", lambda folder, top: (sys.executable, sys.executable))

    yield

    debug.close_all()
    terminals.close_all()


@pytest.fixture
def project(tmp_path, session):
    folder = tmp_path / "shop"
    (folder / "tests").mkdir(parents=True)
    (folder / "sums.py").write_text(SUMS, encoding="utf-8")
    (folder / "broken.py").write_text(BROKEN, encoding="utf-8")
    (folder / "notes.md").write_text("x\n", encoding="utf-8")
    (folder / "tests" / "test_sums.py").write_text("def test_adds():\n    left = 2\n    assert left + 2 == 4\n", encoding="utf-8")

    row = Project(name="shop", path=str(folder))
    session.add(row)
    session.commit()

    return row


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


def until(client, project, status, seconds=25):
    end = time.monotonic() + seconds

    while time.monotonic() < end:
        state = client.get(f"/projects/{project.id}/debug").json()

        if state["status"] == status:
            return state

        time.sleep(0.05)

    raise AssertionError(f"It never was {status}. It is: {client.get(f'/projects/{project.id}/debug').json()}")


def printed(project, state, wanted, seconds=10):
    """What the program has printed in its terminal tab, once it holds what is waited for."""
    end = time.monotonic() + seconds

    while time.monotonic() < end:
        text = terminals.find(project.id, state["terminal"]).text()

        if wanted in text:
            return text

        time.sleep(0.05)

    raise AssertionError(f"{wanted!r} was never printed. This was: {terminals.find(project.id, state['terminal']).text()!r}")


def test_a_file_stops_at_its_breakpoint_and_shows_the_stack_and_the_values_there(client, project):
    assert client.get(f"/projects/{project.id}/debug").json() == {"status": "none", "files": [".py", ".js", ".mjs", ".cjs", ".ts", ".mts"], "servers": []}

    started = client.post(f"/projects/{project.id}/debug/start", json={"file": "sums.py", "breakpoints": {"sums.py": [{"line": 5}]}}).json()

    assert started["name"] == "sums.py" and started["breakpoints"] == {"sums.py": [{"line": 5, "verified": True, "message": ""}]}

    state = until(client, project, "stopped")

    assert state["reason"] == "breakpoint"
    assert [(frame["name"], frame["path"], frame["line"], frame["mine"]) for frame in state["frames"]] == [("total", "sums.py", 5, True), ("<module>", "sums.py", 12, True)]
    assert "starting" in printed(project, state, "starting") and "the answer" not in printed(project, state, "starting")  # in its terminal tab, as far as it has got

    frame = state["frames"][0]["id"]
    scopes = client.get(f"/projects/{project.id}/debug/scopes", params={"frame": frame}).json()
    values = {value["name"]: value for value in client.get(f"/projects/{project.id}/debug/variables", params={"ref": scopes[0]["ref"], "frame": frame}).json()}

    assert scopes[0]["name"] == "Locals" and (values["price"]["value"], values["result"]["value"], values["prices"]["type"]) == ("2", "0", "list")
    assert [part["value"] for part in client.get(f"/projects/{project.id}/debug/variables", params={"ref": values["prices"]["ref"]}).json() if part["name"].isdigit()] == ["2", "3", "5"]  # a list opens to its items
    assert client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "sum(prices) * 2", "frame": frame}).json()["result"] == "20"
    assert client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "nothing_here", "frame": frame}).status_code == 422


def test_it_steps_carries_on_and_ends_with_what_it_printed(client, project):
    client.post(f"/projects/{project.id}/debug/start", json={"file": "sums.py", "breakpoints": {"sums.py": [{"line": 12}]}})

    assert until(client, project, "stopped")["frames"][0]["line"] == 12

    client.post(f"/projects/{project.id}/debug/do", json={"what": "into"})
    assert until(client, project, "stopped")["frames"][0]["name"] == "total"

    client.post(f"/projects/{project.id}/debug/do", json={"what": "out"})
    assert until(client, project, "stopped")["frames"][0]["name"] == "<module>"

    client.post(f"/projects/{project.id}/debug/do", json={"what": "over"})
    assert until(client, project, "stopped")["frames"][0]["line"] == 13

    client.post(f"/projects/{project.id}/debug/do", json={"what": "continue"})
    ended = until(client, project, "ended")

    assert ended["code"] == 0 and ended["frames"] == [] and "the answer is 10" in printed(project, ended, "the answer")
    assert "not stopped" in client.post(f"/projects/{project.id}/debug/do", json={"what": "over"}).json()["detail"] or "Nothing is being debugged" in client.post(f"/projects/{project.id}/debug/do", json={"what": "over"}).json()["detail"]


def test_the_program_can_be_typed_into_while_it_is_debugged(client, project, tmp_path):
    (tmp_path / "shop" / "ask.py").write_text('name = input("Who is it? ")\ngreeting = "Hello " + name\nprint(greeting)\n', encoding="utf-8")

    started = client.post(f"/projects/{project.id}/debug/start", json={"file": "ask.py", "breakpoints": {"ask.py": [{"line": 3}]}}).json()
    printed(project, started, "Who is it?")
    terminals.find(project.id, started["terminal"]).shell.write(b"Ailsa\n")
    state = until(client, project, "stopped")

    assert client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "greeting", "frame": state["frames"][0]["id"]}).json()["result"] == "'Hello Ailsa'"


def test_a_breakpoint_with_a_condition_stops_only_when_it_is_true_and_one_set_later_is_kept(client, project):
    client.post(f"/projects/{project.id}/debug/start", json={"file": "sums.py", "breakpoints": {"sums.py": [{"line": 5, "condition": "price == 5"}]}})
    state = until(client, project, "stopped")
    frame = state["frames"][0]["id"]

    assert client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "result", "frame": frame, "watch": True}).json()["result"] == "5"  # the first two went by

    changed = client.post(f"/projects/{project.id}/debug/breakpoints", json={"path": "sums.py", "breakpoints": [{"line": 13}]}).json()

    assert changed["breakpoints"]["sums.py"] == [{"line": 13, "verified": True, "message": ""}]

    client.post(f"/projects/{project.id}/debug/do", json={"what": "continue"})
    assert until(client, project, "stopped")["frames"][0]["line"] == 13


def test_it_stops_on_an_error_nobody_caught_and_says_what_it_was(client, project):
    client.post(f"/projects/{project.id}/debug/start", json={"file": "broken.py"})
    state = until(client, project, "stopped")

    assert state["reason"] == "exception" and "KeyError" in state["text"] and state["frames"][0]["line"] == 2

    assert client.post(f"/projects/{project.id}/debug/do", json={"what": "stop"}).json()["status"] == "ended"


def test_a_test_is_debugged_by_its_id_and_only_one_the_set_knows(client, project, monkeypatch):
    monkeypatch.setattr(test_tree, "own_python", lambda folder, top: (sys.executable, sys.executable))
    test_tree.sets.clear()
    client.post(f"/projects/{project.id}/test-tree/find", json={"key": "pytest:"})

    refused = client.post(f"/projects/{project.id}/debug/start", json={"tests": "pytest:", "test": "tests/test_sums.py::test_nothing --co"})

    assert refused.status_code == 422 and "not known any more" in refused.json()["detail"]

    client.post(f"/projects/{project.id}/debug/start", json={"tests": "pytest:", "test": "tests/test_sums.py::test_adds", "breakpoints": {"tests/test_sums.py": [{"line": 3}]}})
    state = until(client, project, "stopped")

    assert (state["name"], state["frames"][0]["name"], state["frames"][0]["path"], state["frames"][0]["line"]) == ("test_adds", "test_adds", "tests/test_sums.py", 3)
    test_tree.sets.clear()


def test_what_cannot_be_debugged_is_refused_with_why(client, project):
    assert "no debugger set up for that kind of file" in client.post(f"/projects/{project.id}/debug/start", json={"file": "notes.md"}).json()["detail"]
    assert "not in the project" in client.post(f"/projects/{project.id}/debug/start", json={"file": "../other.py"}).json()["detail"]
    assert "Say which file or test" in client.post(f"/projects/{project.id}/debug/start", json={}).json()["detail"]
    assert "Nothing is being debugged" in client.post(f"/projects/{project.id}/debug/do", json={"what": "continue"}).json()["detail"]
    assert client.post(f"/projects/{project.id}/debug/start", json={"file": "sums.py", "on_error": "sometimes"}).status_code == 422


def test_a_value_whose_type_has_a_summary_is_shown_by_it(client, project, tmp_path):
    pytest.importorskip("numpy")
    (tmp_path / "shop" / "grid.py").write_text("import numpy\n\ngrid = numpy.zeros((3, 4), dtype='float32')\nprint(grid.sum())\n", encoding="utf-8")

    client.post(f"/projects/{project.id}/debug/start", json={"file": "grid.py", "breakpoints": {"grid.py": [{"line": 4}]}})
    frame = until(client, project, "stopped")["frames"][0]["id"]
    scopes = client.get(f"/projects/{project.id}/debug/scopes", params={"frame": frame}).json()
    values = {value["name"]: value["value"] for value in client.get(f"/projects/{project.id}/debug/variables", params={"ref": scopes[0]["ref"], "frame": frame}).json()}

    assert values["grid"] == "(3, 4) float32"


def test_an_agent_is_told_where_it_is_stopped_and_works_out_an_expression_only_when_the_owner_says_yes(client, project, session):
    tools = {tool.name: tool for tool in debug.agent_tools(session.get_bind(), project.id)}

    assert tools["debug_state"].function().startswith("Nothing is being debugged")

    client.post(f"/projects/{project.id}/debug/start", json={"file": "sums.py", "breakpoints": {"sums.py": [{"line": 5}]}})
    until(client, project, "stopped")
    told = tools["debug_state"].function()

    assert told.startswith("sums.py is stopped (breakpoint).") and "> total at sums.py:5" in told and "price = 2 (int)" in told
    assert tools["debug_evaluate"].needs_approval is True and tools["debug_state"].needs_approval is False
    assert tools["debug_evaluate"].function(expression="len(prices)") == "3"


BASKET_JS = """function total(prices) {
  let result = 0;

  for (const price of prices) {
    result += price;
  }

  return result;
}

const basket = { items: [2, 3, 5], owner: "Ailsa" };
console.log("starting");
const answer = total(basket.items);
console.log("the answer is", answer);
"""


@pytest.mark.skipif(__import__("shutil").which("node") is None, reason="Node is not on this computer")
def test_a_javascript_file_is_debugged_through_nodes_own_inspector(client, project, tmp_path):
    (tmp_path / "shop" / "basket.js").write_text(BASKET_JS, encoding="utf-8")

    started = client.post(f"/projects/{project.id}/debug/start", json={"file": "basket.js", "breakpoints": {"basket.js": [{"line": 5, "condition": "price === 5"}]}}).json()

    assert started["language"] == "node" and started["breakpoints"]["basket.js"][0]["line"] == 5

    state = until(client, project, "stopped")

    assert state["reason"] == "breakpoint" and [(frame["name"], frame["path"], frame["line"], frame["mine"]) for frame in state["frames"][:2]] == [("total", "basket.js", 5, True), ("(top of the file)", "basket.js", 13, True)]
    assert "starting" in printed(project, state, "starting")

    scopes = client.get(f"/projects/{project.id}/debug/scopes", params={"frame": 0}).json()
    values = {}

    for scope in scopes[:3]:
        values.update({value["name"]: value for value in client.get(f"/projects/{project.id}/debug/variables", params={"ref": scope["ref"]}).json()})

    assert (values["price"]["value"], values["result"]["value"]) == ("5", "5")  # the condition let the first two by
    assert client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "prices.length * 2", "frame": 0}).json()["result"] == "6"
    assert "nope is not defined" in client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "nope", "frame": 0}).json()["detail"]
    assert client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "result = 99", "frame": 0, "watch": True}).status_code == 422  # a watched value may not change anything

    owner = client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "basket", "frame": 1}).json()

    assert {part["name"]: part["value"] for part in client.get(f"/projects/{project.id}/debug/variables", params={"ref": owner["ref"]}).json()}["owner"] == '"Ailsa"'  # an object opens to its parts

    client.post(f"/projects/{project.id}/debug/do", json={"what": "out"})
    back = until(client, project, "stopped")["frames"][0]

    assert back["name"] == "(top of the file)" and back["line"] in (13, 14)  # back where it was called from: Node counts the line as done once the call is

    client.post(f"/projects/{project.id}/debug/do", json={"what": "continue"})
    ended = until(client, project, "ended")

    assert "the answer is 10" in __import__("re").sub(r"\x1b\[[0-9;]*m", "", printed(project, ended, "the answer"))


@pytest.mark.skipif(__import__("shutil").which("node") is None, reason="Node is not on this computer")
def test_node_steps_a_line_at_a_time_and_into_a_call(client, project, tmp_path):
    (tmp_path / "shop" / "basket.js").write_text(BASKET_JS, encoding="utf-8")

    client.post(f"/projects/{project.id}/debug/start", json={"file": "basket.js", "breakpoints": {"basket.js": [{"line": 12}]}})
    assert until(client, project, "stopped")["frames"][0]["line"] == 12

    client.post(f"/projects/{project.id}/debug/do", json={"what": "over"})
    assert until(client, project, "stopped")["frames"][0]["line"] == 13

    client.post(f"/projects/{project.id}/debug/do", json={"what": "into"})
    inside = until(client, project, "stopped")["frames"][0]

    assert (inside["name"], inside["line"]) == ("total", 2)


@pytest.mark.skipif(__import__("shutil").which("node") is None, reason="Node is not on this computer")
def test_node_stops_on_an_error_nothing_catches_and_says_what_it_was(client, project, tmp_path):
    (tmp_path / "shop" / "broken.js").write_text('const rows = {};\nconsole.log(rows.a.b);\n', encoding="utf-8")

    client.post(f"/projects/{project.id}/debug/start", json={"file": "broken.js"})
    state = until(client, project, "stopped")

    assert state["reason"] == "exception" and "TypeError" in state["text"] and state["frames"][0]["line"] == 2
    assert client.post(f"/projects/{project.id}/debug/do", json={"what": "stop"}).json()["status"] == "ended"


def test_a_typescript_file_needs_tsx_and_says_so(client, project, tmp_path):
    (tmp_path / "shop" / "sums.ts").write_text("const total: number = 1;\nconsole.log(total);\n", encoding="utf-8")

    refused = client.post(f"/projects/{project.id}/debug/start", json={"file": "sums.ts"})

    assert refused.status_code == 422 and "tsx, which this project does not have" in refused.json()["detail"]


def test_a_source_map_gives_the_line_that_was_written_for_each_line_node_runs():
    import base64, json

    # Two lines run, made from lines 1 and 4 of what was written: "AAAA" is line 1, and ";AAGA" moves three lines on
    address = "data:application/json;base64," + base64.b64encode(json.dumps({"version": 3, "sources": ["a.ts"], "mappings": "AAAA;AAGA"}).encode()).decode()

    places = debug.source_map(address, "a.ts")

    assert places == [(0, 0, 1), (1, 0, 4)]
    assert debug.written_line(places, 1, 7) == 4 and debug.runs_at(places, 4) == (1, 0) and debug.runs_at(places, 9) == (8, 0)
    assert debug.written_line([], 4, 0) == 5  # with no map, the line Node is at is the line that was written
    assert debug.source_map("", "a.js") == [] and debug.source_map("data:application/json;base64,!!!", "a.ts") == []


def test_a_python_server_is_told_how_to_start_under_the_debugger_without_its_own_reloading(project):
    python = "/proj/.venv/bin/python"

    assert debug.server_target(project, {"name": "FastAPI", "folder": "backend", "command": f"{python} -m uvicorn main:app --reload --port {{port}}"}) == {"name": "FastAPI", "folder": "backend", "module": "uvicorn", "args": ["main:app", "--port", "0"]}
    assert debug.server_target(project, {"name": "Django", "folder": "", "command": f"{python} manage.py runserver {{port}}"}) == {"name": "Django", "folder": "", "file": "manage.py", "args": ["runserver", "0", "--noreload"]}
    assert debug.server_target(project, {"name": "Vite", "folder": "web", "command": "npm run dev"}) is None


def test_a_real_fastapi_server_is_started_under_the_debugger_and_stops_in_a_route(client, project, tmp_path, monkeypatch):
    pytest.importorskip("uvicorn")
    import urllib.request

    from app.runtime import servers

    monkeypatch.setattr(servers, "own_python", lambda folder, top, run_from=None: (sys.executable, sys.executable))
    (tmp_path / "shop" / "main.py").write_text('from fastapi import FastAPI\n\napp = FastAPI()\n\n\n@app.get("/hello")\ndef hello(name: str = "you"):\n    greeting = "Hello " + name\n    return {"said": greeting}\n', encoding="utf-8")

    offered = client.get(f"/projects/{project.id}/debug").json()["servers"]

    assert [server["name"] for server in offered] == ["FastAPI"]

    started = client.post(f"/projects/{project.id}/debug/start", json={"server": offered[0]["key"], "breakpoints": {"main.py": [{"line": 9}]}}).json()
    text = printed(project, started, "Uvicorn running on", seconds=30)
    port = __import__("re").search(r"127\.0\.0\.1:(\d+)", servers.DRAWING.sub("", text)).group(1)

    assert servers.running[(project.id, offered[0]["key"])][0] == started["terminal"]  # the Servers panel knows it by this terminal

    threading_answer = {}
    import threading

    threading.Thread(target=lambda: threading_answer.update(body=urllib.request.urlopen(f"http://127.0.0.1:{port}/hello?name=Ailsa", timeout=30).read().decode()), daemon=True).start()
    state = until(client, project, "stopped")

    assert (state["frames"][0]["name"], state["frames"][0]["path"], state["frames"][0]["line"]) == ("hello", "main.py", 9)
    assert client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "greeting", "frame": state["frames"][0]["id"]}).json()["result"] == "'Hello Ailsa'"

    client.post(f"/projects/{project.id}/debug/do", json={"what": "continue"})
    end = time.monotonic() + 10

    while "body" not in threading_answer and time.monotonic() < end:
        time.sleep(0.05)

    assert threading_answer.get("body") == '{"said":"Hello Ailsa"}'  # and the request it was holding is answered
    servers.running.pop((project.id, offered[0]["key"]), None)


@pytest.mark.skipif(not __import__("os").environ.get("TSX_MODULES"), reason="needs a node_modules folder that has tsx: name it in TSX_MODULES")
def test_a_typescript_file_stops_on_the_line_that_was_written(client, project, tmp_path):
    import os

    (tmp_path / "shop" / "node_modules").symlink_to(os.environ["TSX_MODULES"], target_is_directory=True)
    (tmp_path / "shop" / "basket.ts").write_text("interface Basket {\n  items: number[];\n}\n\n// not in what Node runs\n\nfunction total(prices: number[]): number {\n  let result: number = 0;\n\n  for (const price of prices) {\n    result += price;\n  }\n\n  return result;\n}\n\nconst basket: Basket = { items: [2, 3, 5] };\nconsole.log(total(basket.items));\n", encoding="utf-8")

    client.post(f"/projects/{project.id}/debug/start", json={"file": "basket.ts", "breakpoints": {"basket.ts": [{"line": 11, "condition": "price === 3"}]}})
    state = until(client, project, "stopped")

    assert (state["frames"][0]["name"], state["frames"][0]["path"], state["frames"][0]["line"]) == ("total", "basket.ts", 11)
    assert client.post(f"/projects/{project.id}/debug/evaluate", json={"expression": "result", "frame": 0}).json()["result"] == "2"
