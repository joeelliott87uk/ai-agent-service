"""The debugger, against the real debugpy running real programs."""
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Project
from app.runtime import debug, test_tree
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


def test_a_file_stops_at_its_breakpoint_and_shows_the_stack_and_the_values_there(client, project):
    assert client.get(f"/projects/{project.id}/debug").json() == {"status": "none", "files": [".py"]}

    started = client.post(f"/projects/{project.id}/debug/start", json={"file": "sums.py", "breakpoints": {"sums.py": [{"line": 5}]}}).json()

    assert started["name"] == "sums.py" and started["breakpoints"] == {"sums.py": [{"line": 5, "verified": True, "message": ""}]}

    state = until(client, project, "stopped")

    assert state["reason"] == "breakpoint"
    assert [(frame["name"], frame["path"], frame["line"], frame["mine"]) for frame in state["frames"]] == [("total", "sums.py", 5, True), ("<module>", "sums.py", 12, True)]
    assert "".join(piece["text"] for piece in state["output"]) == "starting\n"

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

    seen = client.get(f"/projects/{project.id}/debug").json()["output_at"]
    client.post(f"/projects/{project.id}/debug/do", json={"what": "continue"})
    ended = until(client, project, "ended")

    assert ended["code"] == 0 and ended["frames"] == []
    assert "".join(piece["text"] for piece in client.get(f"/projects/{project.id}/debug", params={"since": seen}).json()["output"]) == "the answer is 10\n"  # only what is new since
    assert "not stopped" in client.post(f"/projects/{project.id}/debug/do", json={"what": "over"}).json()["detail"] or "Nothing is being debugged" in client.post(f"/projects/{project.id}/debug/do", json={"what": "over"}).json()["detail"]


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
