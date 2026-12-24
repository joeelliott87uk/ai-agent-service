"""A project's tests, run beside the review of what an agent changed.

The tests are found the way a project's servers are: by its files. A Node project that has a test script is tested with
it, and a Python project that has tests is tested with pytest, by the Python the project keeps for itself. Each runs in
a terminal the owner can read, and how it ended is kept with the state of the files it ran on, so a result says whether
it covers the files as they are now or was from before the last change. An agent runs them through the same door, so
what it found is on the page too and not only in its own words.
"""

import json
import shutil
import time
import uuid
from pathlib import Path

from app.runtime import folders, terminals
from app.runtime.servers import DRAWING, NODE_MANAGERS, Refused, need, own_python, places

NO_TESTS = "no test specified"  # what a new package.json says where its tests would be
PYTEST_SIGNS = ("pytest.ini", "conftest.py", "tests", "test")  # a file or folder that says a Python project has tests
WAIT_SECONDS = 600  # how long an agent waits for the tests it started
SAID_CHARS = 6000  # how much of what the tests printed an agent is given: the end, where the result is
NOBODY = uuid.UUID(int=0)  # the folder is looked at on nobody's behalf: its state is the same whoever asks

last = {}  # (project id, key) -> the terminal the tests last ran in, and the state of the files when they started


def node_tests(folder, project):
    try:
        package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        script = (package.get("scripts") or {}).get("test")
    except (OSError, ValueError, AttributeError, TypeError):
        return None

    if not isinstance(script, str) or not script.strip() or NO_TESTS in script:
        return None

    manager = next((program for file, program in NODE_MANAGERS if (folder / file).exists()), "npm")

    return {"name": "Node tests", "command": f"{manager} test", "needs": [need(f"{manager} is installed", shutil.which(manager))]}


def python_tests(folder, project):
    try:
        signs = any((folder / sign).exists() for sign in PYTEST_SIGNS) or any(folder.glob("test_*.py"))
    except OSError:
        signs = False

    if not signs:
        return None

    python, real = own_python(folder, project)

    return {"name": "Python tests", "command": f"{python} -m pytest -q", "needs": [need("Python is installed", real)]}


KINDS = (node_tests, python_tests)  # every way of finding a project's tests. Each is given a folder and says what it found there


def found_in(project):
    """Every set of tests the project has, in its own folder and the folders straight under it."""
    top = Path(project.path)
    found = []

    for folder in places(top) if top.is_dir() else []:
        for find in KINDS:
            tests = find(folder, top)

            if tests:
                inside = "" if folder == top else folder.name
                found.append({"key": f"{tests['name']}:{inside}", "folder": inside, **tests})

    return found


def files_now(project):
    """A name for the state of the project's files, which is the same as long as none of them changes."""
    try:
        return folders.snapshots_for(NOBODY, Path(project.path), NOBODY).tree()
    except Exception:
        return None


def listing(project):
    """Every set of tests with how its last run ended, and whether that run was on the files as they are now."""
    now = None
    shown = []

    for tests in found_in(project):
        ran = last.get((project.id, tests["key"]))
        terminal = None

        if ran:
            try:
                terminal = terminals.find(project.id, ran["terminal"])
            except LookupError:
                last.pop((project.id, tests["key"]), None)

        state = "never" if terminal is None else "running" if not terminal.ended else "passed" if terminal.code == 0 else "failed"

        if terminal is not None and now is None:
            now = files_now(project)

        shown.append({
            **tests, "state": state, "code": terminal.code if terminal is not None and terminal.ended else None, "terminal": terminal.id if terminal else None,
            "covers_now": terminal is not None and ran["files"] is not None and ran["files"] == now,  # nothing has changed since it started
            "ready": all(item["met"] for item in tests["needs"]),
        })

    return shown


def run(project, key=None):
    """Runs the project's tests, or the one set named, each in a terminal of its own. A set that is running is started
    again. Returns the terminals."""
    wanted = [tests for tests in found_in(project) if key is None or tests["key"] == key]

    if key is not None and not wanted:
        raise LookupError("Tests not found")

    if not wanted:
        raise Refused("No tests were found in this project.")

    files = files_now(project)
    started = []

    for tests in wanted:
        if not all(item["met"] for item in tests["needs"]):
            raise Refused(f"{tests['name']} cannot run: {next(item['name'] for item in tests['needs'] if not item['met']).lower()} is not so yet.")

        before = last.pop((project.id, tests["key"]), None)

        if before:
            try:
                terminals.close(terminals.find(project.id, before["terminal"]))
            except LookupError:
                pass

        try:
            # CI is how a test runner is told nobody is watching: without it some wait for files to change and never end
            terminal = terminals.start(project, run=tests["command"], inside=tests["folder"], name=f"{tests['name']} ({tests['folder']})" if tests["folder"] else tests["name"], settings={"CI": "1"})
        except terminals.Refused as error:
            raise Refused(str(error))

        last[(project.id, tests["key"])] = {"terminal": terminal.id, "files": files}
        started.append(terminal)

    return started


def run_and_wait(project, seconds=WAIT_SECONDS, pause=0.5, clock=time.monotonic, wait=time.sleep):
    """Runs every set of tests and waits for them to end, for an agent to be told how they went. What it is told is the
    end of what each printed, where a test runner puts its result."""
    try:
        started = run(project)
    except Refused as error:
        return f"Error: {error}"

    until = clock() + seconds

    while clock() < until and not all(terminal.ended for terminal in started):
        wait(pause)

    told = []

    for terminal in started:
        said = DRAWING.sub("", terminal.text()).replace("\r", "")[-SAID_CHARS:].strip()
        how = "did not finish in time" if not terminal.ended else "passed" if terminal.code == 0 else f"failed with exit code {terminal.code}"
        told.append(f"{terminal.name}: {how}.\n{said}")

    return "\n\n".join(told)
