"""The test tree, against the real pytest on a small project made for each test, and against the report vitest and jest
write, which is read from a file as they would leave it."""
import json
import sys
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Project
from app.runtime import terminals, test_tree
from main import app

pytestmark = pytest.mark.skipif(terminals.WINDOWS, reason="these run real commands the way Linux and macOS do")

SUMS = '''import pytest


def test_adds():
    assert 1 + 1 == 2


def test_takes_away():
    total = 5 - 3

    assert total == 3


@pytest.mark.parametrize("number", [1, 2])
def test_is_small(number):
    assert number < 10


class TestWords:
    def test_joins(self):
        assert "a" + "b" == "ab"

    @pytest.mark.skip(reason="not written yet")
    def test_splits(self):
        pass
'''


@pytest.fixture(autouse=True)
def nothing_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(test_tree, "REPORTS", tmp_path / "reports")
    test_tree.sets.clear()

    yield

    terminals.close_all()
    test_tree.sets.clear()


@pytest.fixture
def project(tmp_path, session, monkeypatch):
    folder = tmp_path / "shop"
    (folder / "tests").mkdir(parents=True)
    (folder / "tests" / "test_sums.py").write_text(SUMS, encoding="utf-8")
    monkeypatch.setattr(test_tree, "own_python", lambda folder, top: (sys.executable, sys.executable))  # this Python has pytest; the project has none of its own
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")  # a file changed twice in one second is otherwise run as it was before

    row = Project(name="shop", path=str(folder))
    session.add(row)
    session.commit()

    return row


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


def ended(client, project, seconds=30):
    until = time.monotonic() + seconds

    while time.monotonic() < until:
        found = client.get(f"/projects/{project.id}/test-tree").json()

        if not any(tests["running"] for tests in found):
            return found

        time.sleep(0.05)

    raise AssertionError("The tests never ended")


def printed(project, found):
    return test_tree.DRAWING.sub("", terminals.find(project.id, found["terminal"]).text())


def by_name(found):
    return {test["name"]: test for file in found["files"] for test in file["tests"]}


def test_a_projects_tests_are_found_one_by_one_without_running_them(client, project):
    before = client.get(f"/projects/{project.id}/test-tree").json()

    assert [(tests["key"], tests["title"], tests["found"], tests["ready"], tests["files"]) for tests in before] == [("pytest:", "pytest", False, True, [])]

    found = client.post(f"/projects/{project.id}/test-tree/find", json={"key": "pytest:"}).json()[0]
    tests = by_name(found)

    assert found["found"] is True and [file["path"] for file in found["files"]] == ["tests/test_sums.py"]
    assert list(tests) == ["test_adds", "test_takes_away", "test_is_small[1]", "test_is_small[2]", "TestWords > test_joins", "TestWords > test_splits"]  # in the order they are written
    assert (tests["test_adds"]["line"], tests["TestWords > test_joins"]["line"], tests["test_is_small[2]"]["line"]) == (4, 20, 15)
    assert found["counts"] == {"passed": 0, "failed": 0, "skipped": 0, "none": 6} and tests["test_adds"]["id"] == "tests/test_sums.py::test_adds"


def test_running_everything_says_how_each_test_ended_and_where_a_failure_stopped(client, project):
    started = client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:"}).json()

    assert started["terminal"]["name"] == "pytest" and started["tests"][0]["running"] is True

    found = ended(client, project)[0]
    tests = by_name(found)

    assert found["counts"] == {"passed": 4, "failed": 1, "skipped": 1, "none": 0} and found["covers_now"] is True and found["errors"] == []
    assert tests["test_takes_away"]["state"] == "failed" and tests["test_takes_away"]["at"] == 11 and "assert 2 == 3" in tests["test_takes_away"]["message"]
    assert tests["TestWords > test_splits"]["state"] == "skipped" and "not written yet" in tests["TestWords > test_splits"]["message"]
    assert tests["test_adds"]["message"] == "" and tests["test_adds"]["line"] == 4
    assert list((test_tree.REPORTS).iterdir()) == []  # the report is read once and not left behind


def test_one_test_or_one_file_or_only_what_failed_is_run_and_the_rest_keep_their_results(client, project, tmp_path):
    client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:"})
    ended(client, project)

    (tmp_path / "shop" / "tests" / "test_sums.py").write_text(SUMS.replace("total == 3", "total == 2"), encoding="utf-8")

    assert client.get(f"/projects/{project.id}/test-tree").json()[0]["covers_now"] is False  # a file changed since they ran

    again = client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:", "failed": True}).json()

    assert again["terminal"]["name"] == "pytest: 1 chosen"

    found = ended(client, project)[0]

    assert found["counts"] == {"passed": 5, "failed": 0, "skipped": 1, "none": 0}  # the one that failed now passes, and the others are as they were
    assert "1 passed" in printed(project, found)
    assert client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:", "failed": True}).json()["detail"] == "No test failed last time."

    client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:", "tests": ["tests/test_sums.py::test_is_small[2]", "tests/test_sums.py::TestWords::test_joins"]})

    assert "2 passed" in printed(project, ended(client, project)[0])

    client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:", "files": ["tests/test_sums.py"]})

    assert "5 passed, 1 skipped" in printed(project, ended(client, project)[0])


def test_only_tests_the_set_is_known_to_have_reach_the_command_line(client, project):
    client.post(f"/projects/{project.id}/test-tree/find", json={"key": "pytest:"})

    refused = client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:", "tests": ['x" && touch owned && echo "'], "files": ["../../etc/passwd"]})

    assert refused.status_code == 422 and "not known any more" in refused.json()["detail"]
    assert client.post(f"/projects/{project.id}/test-tree/run", json={"key": "nothing:"}).status_code == 404
    assert client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:", "more": 1}).status_code == 422


def test_a_name_that_a_command_line_would_read_wrongly_is_run_by_its_function_or_its_file():
    plain = {"id": "tests/test_a.py::test_x[a b]", "file": "tests/test_a.py"}
    odd = {"id": 'tests/test_a.py::test_x[say "hi"]', "file": "tests/test_a.py"}
    worse = {"id": 'tests/test_a.py::test_$HOME[1]', "file": "tests/test_a.py"}

    assert [test_tree.pytest_target(test) for test in (plain, odd, worse)] == ["tests/test_a.py::test_x[a b]", "tests/test_a.py::test_x", "tests/test_a.py"]
    assert test_tree.named([{"name": "cart > adds (twice)"}]) == ["-t", '"^cart (> )?adds \\(twice\\)"']
    assert test_tree.named([{"name": 'cart > says "hi"'}]) == [] and test_tree.named([{"name": "a"}, {"name": "b"}]) == []


def test_too_many_to_name_are_run_by_their_files(client, project, monkeypatch):
    client.post(f"/projects/{project.id}/test-tree/find", json={"key": "pytest:"})
    by_file = test_tree.pytest_command({"python": sys.executable}, [], ["tests/test_sums.py"], str(test_tree.REPORTS / f"{'0' * 32}.xml"))
    monkeypatch.setattr(test_tree, "COMMAND_CHARS", len(by_file) + 5)  # room to name the file, and not three tests

    started = client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:", "tests": ["tests/test_sums.py::test_adds", "tests/test_sums.py::test_takes_away", "tests/test_sums.py::test_is_small[1]"]}).json()

    assert started["terminal"]["name"] == "pytest: 1 chosen"
    assert ended(client, project)[0]["counts"]["passed"] == 4  # the whole file ran


def test_a_file_that_cannot_be_read_for_its_tests_is_said_with_why_and_the_rest_still_show(client, project, tmp_path):
    (tmp_path / "shop" / "tests" / "test_broken.py").write_text("import nothing_called_this\n\ndef test_never():\n    pass\n", encoding="utf-8")

    found = client.post(f"/projects/{project.id}/test-tree/find", json={"key": "pytest:"}).json()[0]

    assert [error["file"] for error in found["errors"]] == ["tests/test_broken.py"] and len(by_name(found)) == 6

    client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:"})
    found = ended(client, project)[0]

    assert found["errors"][0]["file"] == "tests/test_broken.py" and "nothing_called_this" in found["errors"][0]["message"] and found["counts"]["passed"] == 4


def test_a_run_that_leaves_no_report_says_so(client, project, monkeypatch):
    monkeypatch.setitem(test_tree.RUNNERS[0], "command", lambda setup, tests, files, report: "echo broke && exit 3")

    client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:"})

    assert "ended without a report" in ended(client, project)[0]["errors"][0]["message"]


def test_tests_that_are_running_are_not_started_twice(client, project, monkeypatch):
    monkeypatch.setitem(test_tree.RUNNERS[0], "command", lambda setup, tests, files, report: "sleep 5")

    assert client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:"}).status_code == 200
    assert "running already" in client.post(f"/projects/{project.id}/test-tree/run", json={"key": "pytest:"}).json()["detail"]


def test_the_report_vitest_and_jest_write_is_read_test_by_test(tmp_path):
    folder = tmp_path / "web"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "cart.test.ts").write_text("describe('cart', () => {\n  it('adds', () => {});\n  it('takes away', () => {\n    expect(1).toBe(2);\n  });\n});\n", encoding="utf-8")
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"testResults": [
        {"name": str(folder / "src" / "cart.test.ts"), "status": "failed", "assertionResults": [
            {"ancestorTitles": ["cart"], "title": "adds", "status": "passed", "duration": 12, "failureMessages": []},
            {"ancestorTitles": ["cart"], "title": "takes away", "status": "failed", "duration": 3, "failureMessages": [f"AssertionError: expected 1 to be 2\n    at {folder}/src/cart.test.ts:4:15"]},
            {"ancestorTitles": ["cart"], "title": "later", "status": "pending", "failureMessages": []},
        ]},
        {"name": str(folder / "src" / "broken.test.ts"), "status": "failed", "message": "SyntaxError: Unexpected token", "assertionResults": []},
    ]}), encoding="utf-8")

    results, errors = test_tree.node_read(str(report), folder)

    assert [(result["id"], result["state"], result["at"]) for result in results] == [("src/cart.test.ts::cart > adds", "passed", None), ("src/cart.test.ts::cart > takes away", "failed", 4), ("src/cart.test.ts::cart > later", "skipped", None)]
    assert errors == [{"file": "src/broken.test.ts", "message": "SyntaxError: Unexpected token"}]
    assert test_tree.line_of(folder, "src/cart.test.ts", "cart > takes away") == 3


def test_node_runners_are_known_by_what_the_project_depends_on_and_their_commands_name_the_report(tmp_path, monkeypatch):
    folder = tmp_path / "web"
    folder.mkdir()
    (folder / "package.json").write_text(json.dumps({"devDependencies": {"vitest": "^3"}}), encoding="utf-8")
    monkeypatch.setattr(test_tree.shutil, "which", lambda program: f"/usr/bin/{program}")

    found = test_tree.found_in(SimpleNamespace(id=uuid.uuid4(), path=str(tmp_path)))

    assert [(tests["key"], [item["met"] for item in tests["setup"]["needs"]]) for tests in found] == [("vitest:web", [True, False])]  # its packages are not installed

    vitest, jest = test_tree.RUNNERS[1]["command"], test_tree.RUNNERS[2]["command"]
    one = {"id": "src/cart.test.ts::cart > adds", "file": "src/cart.test.ts", "name": "cart > adds"}

    assert vitest({}, [], [], "/tmp/r.json") == 'npx vitest run --reporter=default --reporter=json --outputFile.json="/tmp/r.json"'
    assert vitest({}, [one], [], "/tmp/r.json") == 'npx vitest run "src/cart.test.ts" -t "^cart (> )?adds" --reporter=default --reporter=json --outputFile.json="/tmp/r.json"'
    assert jest({}, [], ["src/cart.test.ts"], "/tmp/r.json") == 'npx jest "src/cart.test.ts" --json --outputFile="/tmp/r.json"'


def test_an_agent_is_told_the_count_and_each_failure_with_its_id_and_runs_one_again(project, session):
    tools = {tool.name: tool for tool in test_tree.agent_tools(session.get_bind(), project.id)}
    told = tools["run_tests"].function()

    assert told.startswith("pytest: 4 passed, 1 failed, 1 skipped.")
    assert "FAILED tests/test_sums.py:11 test_takes_away (its id is tests/test_sums.py::test_takes_away)" in told and "assert 2 == 3" in told
    assert tools["run_tests"].needs_approval is True

    again = tools["run_tests"].function(tests=["tests/test_sums.py::test_takes_away"])

    assert again.startswith("pytest: 4 passed, 1 failed, 1 skipped.") and "1 chosen" in terminals.find(project.id, test_tree.sets[(project.id, "pytest:")]["terminal"]).name
    assert tools["run_tests"].function(tests=["nothing::here"]).startswith("Error: none of those is the id of a test")
