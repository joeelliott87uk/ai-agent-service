"""A project's tests one by one: each test found, run alone or with others, and shown with how it ended.

`checks` runs a project's whole set of tests and says pass or fail. This goes inside the set. A runner is a row in
RUNNERS that says how to tell a folder uses it, how to list its tests without running them, how to run some of them so
that a report is written, and how to read that report. Adding a test runner is adding a row.

A run happens in a terminal the owner can read, the same as everything else that runs. The report goes to a file outside
the project, and is read once the terminal ends. What is kept is every test with its last result, and the state of the
files that result was on, so the page can say when a result is from before the last change.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from app.runtime import terminals
from app.runtime.checks import PYTEST_SIGNS, files_now
from app.runtime.servers import DRAWING, Refused, need, own_python, places

FIND_SECONDS = 120  # how long listing a project's tests may take
WAIT_SECONDS = 600  # how long an agent waits for the tests it started
MESSAGE_CHARS = 4000  # how much of a failure is kept for each test
COMMAND_CHARS = 6000  # a command line longer than this is not sent: Windows takes about 8000
TOLD_FAILURES = 20  # how many failures an agent is told in full
REPORTS = Path(tempfile.gettempdir()) / "ai-agent-service-tests"
BETWEEN = " > "  # between the names of a test and what it is inside, as shown

# A name that can go inside double quotes on a command line, on Windows and elsewhere, and be read as itself
PLAIN = re.compile(r"[^\"%$`\\!\r\n]*")

sets = {}  # (project id, key) -> what is known of one set of tests: see `fresh`


def fresh():
    return {"tests": {}, "files": [], "errors": [], "found": False, "terminal": None, "report": None, "all": False, "asked": None, "state": None}


def quoted(text):
    return f'"{text}"'


def said(done):
    return DRAWING.sub("", f"{done.stdout or ''}\n{done.stderr or ''}").replace("\r", "").strip()


def asked(program, folder, top):
    """Runs a test runner to ask it something, quietly, and returns what it did. None when it could not be run at all."""
    try:
        return subprocess.run(program, cwd=str(folder), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=FIND_SECONDS,
                              stdin=subprocess.DEVNULL, env={**terminals.clean_environment(top, folder), "CI": "1"})
    except (OSError, subprocess.TimeoutExpired):
        return None


def inside(folder, file):
    """A file a runner named, as a path from the folder its tests are run in."""
    path = Path(file)

    try:
        return path.resolve().relative_to(folder.resolve()).as_posix() if path.is_absolute() else path.as_posix()
    except ValueError:
        return path.as_posix()


def line_of(folder, file, name):
    """The line a test starts on, found by its name in its file, or None. Good enough to open the file in the right place."""
    title = name.split(BETWEEN)[-1].split("[")[0].strip()

    try:
        lines = (folder / file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None

    starts = re.compile(rf"\bdef\s+{re.escape(title)}\b|['\"`]{re.escape(title)}['\"`]")

    return next((number for number, line in enumerate(lines, 1) if starts.search(line)), None)


def failed_at(file, text):
    """The line of a test's own file that a failure names last, which is where it stopped."""
    found = re.findall(rf"{re.escape(Path(file).name)}:(\d+)", text or "")

    return int(found[-1]) if found else None


# --- pytest -----------------------------------------------------------------------------------------------------

def pytest_found(folder, top):
    try:
        signs = any((folder / sign).exists() for sign in PYTEST_SIGNS) or any(folder.glob("test_*.py"))
    except OSError:
        signs = False

    if not signs:
        return None

    python, real = own_python(folder, top)

    return {"python": python, "real": real, "needs": [need("Python is installed", real)]}


def pytest_find(setup, folder, top):
    done = asked([setup["real"], "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"], folder, top)

    if done is None:
        return [], [], [{"file": "", "message": "pytest could not be asked for its tests. It may not be installed in this project's Python."}]

    tests, errors = [], []

    for line in said(done).splitlines():
        test = re.fullmatch(r"(\S.*?\.py)::(\S.*)", line.strip())
        error = re.match(r"ERROR\s+(\S+?\.py)(?:\s+-\s+(.*))?", line.strip())

        if test:
            tests.append({"id": line.strip(), "file": test.group(1), "name": BETWEEN.join(test.group(2).split("::"))})
        elif error:
            errors.append({"file": error.group(1), "message": error.group(2) or "This file could not be read for its tests."})

    if not tests and not errors and done.returncode not in (0, 5):  # 5 is pytest saying it found none
        errors.append({"file": "", "message": said(done)[-MESSAGE_CHARS:] or "pytest ended without listing any tests."})

    return tests, [], errors


def pytest_target(test):
    """A test as pytest is told to run it. One whose own name cannot go on a command line is run with the others of its
    function, which is the same name without what is in the brackets."""
    return test["id"] if PLAIN.fullmatch(test["id"]) else test["id"].split("[")[0] if PLAIN.fullmatch(test["id"].split("[")[0]) else test["file"]


def pytest_command(setup, tests, files, report):
    targets = list(dict.fromkeys([*files, *(pytest_target(test) for test in tests)]))

    # A file that cannot be read for its tests is reported, and does not stop the others from running
    return " ".join([setup["python"], "-m", "pytest", "-q", "--continue-on-collection-errors", *(quoted(target) for target in targets), "-o", "junit_family=xunit1", f"--junitxml={quoted(report)}"])


def pytest_read(report, folder):
    results, errors = [], []

    for case in ElementTree.parse(report).getroot().iter("testcase"):
        file, name, classname = case.get("file") or "", case.get("name") or "", case.get("classname") or ""
        bad = next((child for child in case if child.tag in ("failure", "error")), None)
        skipped = case.find("skipped")
        text = "" if bad is None else "\n".join(part for part in (bad.get("message"), (bad.text or "").strip()) if part)

        if not classname and bad is not None:  # a file that could not be read for its tests, which is reported as if it were one
            errors.append({"file": file.replace("\\", "/") or name.replace(".", "/") + ".py", "message": text[-MESSAGE_CHARS:]})
            continue

        module = file[:-3].replace("/", ".").replace("\\", ".")
        classes = classname[len(module) + 1:].split(".") if classname.startswith(module + ".") else []
        file = file.replace("\\", "/")

        results.append({
            "id": "::".join([file, *classes, name]), "file": file, "name": BETWEEN.join([*classes, name]),
            "state": "failed" if bad is not None else "skipped" if skipped is not None else "passed",
            "message": text[-MESSAGE_CHARS:] if bad is not None else (skipped.get("message") or "") if skipped is not None else "",
            "at": failed_at(file, text) if bad is not None else None, "seconds": float(case.get("time") or 0),
        })

    return results, errors


# --- vitest and jest, which write the same report ---------------------------------------------------------------------

def node_found(package):
    def found(folder, top):
        try:
            said_by = json.loads((folder / "package.json").read_text(encoding="utf-8"))
            uses = package in {**(said_by.get("devDependencies") or {}), **(said_by.get("dependencies") or {})}
        except (OSError, ValueError, AttributeError, TypeError):
            return None

        if not uses:
            return None

        return {"npx": shutil.which("npx"), "needs": [need("Node is installed", shutil.which("npx")), need("Its packages are installed", (folder / "node_modules").is_dir())]}

    return found


def json_in(text, opens):
    """The JSON a program printed among whatever else it printed, or None."""
    for start in (index for index, letter in enumerate(text) if letter == opens):
        try:
            return json.JSONDecoder().raw_decode(text[start:])[0]
        except ValueError:
            continue

    return None


def vitest_find(setup, folder, top):
    done = asked([setup["npx"], "vitest", "list", "--json"], folder, top)
    listed = json_in(done.stdout or "", "[") if done is not None else None

    if not isinstance(listed, list):
        return [], [], [{"file": "", "message": (said(done)[-MESSAGE_CHARS:] if done is not None else "") or "vitest could not be asked for its tests."}]

    tests = [{"id": f"{inside(folder, one['file'])}::{one['name']}", "file": inside(folder, one["file"]), "name": one["name"]} for one in listed if isinstance(one, dict) and one.get("file") and one.get("name")]

    return tests, [], []


def jest_find(setup, folder, top):
    """jest only says which files hold tests. The tests in them are known once they have run."""
    done = asked([setup["npx"], "jest", "--listTests", "--json"], folder, top)
    listed = json_in(done.stdout or "", "[") if done is not None else None

    if not isinstance(listed, list):
        return [], [], [{"file": "", "message": (said(done)[-MESSAGE_CHARS:] if done is not None else "") or "jest could not be asked for its tests."}]

    return [], [inside(folder, file) for file in listed if isinstance(file, str)], []


def named(tests):
    """How one test is asked for by name: the words of its name, in order. Only for one test whose name can go on a
    command line. Otherwise its whole file is run, which is never wrong, only more."""
    if len(tests) != 1 or not PLAIN.fullmatch(tests[0]["name"]):
        return []

    # Between the name of a test and what it is inside, a runner puts a space or " > ", by runner and by version
    return ["-t", quoted("^" + " (> )?".join(re.escape(part).replace("\\ ", " ") for part in tests[0]["name"].split(BETWEEN)))]


def node_command(start, report_as):
    def command(setup, tests, files, report):
        targets = list(dict.fromkeys([*files, *(test["file"] for test in tests)]))

        return " ".join([*start, *(quoted(target) for target in targets), *(named(tests) if not files else []), *(part.format(report=quoted(report)) for part in report_as)])

    return command


def node_read(report, folder):
    results, errors = [], []
    states = {"passed": "passed", "failed": "failed"}

    for found in json.loads(Path(report).read_text(encoding="utf-8")).get("testResults") or []:
        file = inside(folder, found.get("name") or "")
        cases = found.get("assertionResults") or []

        if found.get("status") == "failed" and not cases:
            errors.append({"file": file, "message": DRAWING.sub("", found.get("message") or "This file could not be run.")[-MESSAGE_CHARS:]})

        for case in cases:
            name = BETWEEN.join([*(case.get("ancestorTitles") or []), case.get("title") or ""])
            text = DRAWING.sub("", "\n".join(case.get("failureMessages") or []))
            state = states.get(case.get("status"), "skipped")

            results.append({
                "id": f"{file}::{name}", "file": file, "name": name, "state": state, "message": text[-MESSAGE_CHARS:] if state == "failed" else "",
                "at": failed_at(file, text) if state == "failed" else None, "seconds": (case.get("duration") or 0) / 1000,
            })

    return results, errors


RUNNERS = (
    {"id": "pytest", "title": "pytest", "report": "xml", "found": pytest_found, "find": pytest_find, "command": pytest_command, "read": pytest_read},
    {"id": "vitest", "title": "Vitest", "report": "json", "found": node_found("vitest"), "find": vitest_find,
     "command": node_command(("npx", "vitest", "run"), ("--reporter=default", "--reporter=json", "--outputFile.json={report}")), "read": node_read},
    {"id": "jest", "title": "Jest", "report": "json", "found": node_found("jest"), "find": jest_find,
     "command": node_command(("npx", "jest"), ("--json", "--outputFile={report}")), "read": node_read},
)


# --- what the page and agents are given ---------------------------------------------------------------------------------

def found_in(project):
    """Every set of tests in the project: each runner, in the project's own folder and the folders straight under it."""
    top = Path(project.path)
    found = []

    at_top = set()

    for folder in places(top) if top.is_dir() else []:
        for runner in RUNNERS:
            # A runner at the top of the project runs the tests in the folders under it too, so they are not found twice
            setup = runner["found"](folder, top) if runner["id"] not in at_top else None

            if setup:
                within = "" if folder == top else folder.name

                if folder == top:
                    at_top.add(runner["id"])
                found.append({"key": f"{runner['id']}:{within}", "runner": runner, "folder": within, "at": folder, "top": top, "setup": setup})

    return found


def one(project, key):
    for tests in found_in(project):
        if tests["key"] == key:
            return tests

    raise LookupError("Tests not found")


def kept(project, key):
    return sets.setdefault((project.id, key), fresh())


def with_lines(tests, test):
    return {**test, "line": line_of(tests["at"], test["file"], test["name"])}


def find(project, key):
    """Asks a runner for its tests and keeps them, with the results already known for the ones that are still there."""
    tests = one(project, key)

    if not all(item["met"] for item in tests["setup"]["needs"]):
        raise Refused(f"These tests cannot be looked for: {next(item['name'] for item in tests['setup']['needs'] if not item['met']).lower()} is not so yet.")

    known = kept(project, key)
    listed, files, errors = tests["runner"]["find"](tests["setup"], tests["at"], tests["top"])

    if listed or not errors:  # a runner that could not answer leaves what was known as it was
        if listed or not files:  # one that only names files (jest) keeps the tests its runs have shown
            never = {"state": "none", "message": "", "at": None, "seconds": None}
            known["tests"] = {test["id"]: {**never, **known["tests"].get(test["id"], {}), **with_lines(tests, test)} for test in listed}

        known["files"] = files

    known["errors"] = errors
    known["found"] = True


def take_report(project, tests, known):
    """Reads the report of a run that has ended into what is known, once."""
    report, known["report"] = known["report"], None

    try:
        results, errors = tests["runner"]["read"](report, tests["at"])
    except (OSError, ValueError, ElementTree.ParseError):
        known["errors"] = [{"file": "", "message": "The run ended without a report, so nothing is known of how each test went. Its terminal says what happened."}]
        return
    finally:
        try:
            os.unlink(report)
        except OSError:
            pass

    if known["all"]:  # everything ran, so a test that was not reported is no longer there
        known["tests"] = {}

    for result in results:
        # A runner asked for one test by name reports the others in its file as skipped. They were not asked for, so
        # what is known of them stays
        if result["state"] == "skipped" and known["asked"] and result["id"] not in known["asked"]:
            continue

        known["tests"][result["id"]] = with_lines(tests, result)

    known["errors"] = errors
    known["found"] = True


def shown(project, tests, now):
    known = kept(project, tests["key"])
    terminal = None

    if known["terminal"]:
        try:
            terminal = terminals.find(project.id, known["terminal"])
        except LookupError:
            known["terminal"] = None

    running = terminal is not None and not terminal.ended

    if known["report"] and not running:
        take_report(project, tests, known)

    by_file = {file: [] for file in known["files"]}

    for test in known["tests"].values():
        by_file.setdefault(test["file"], []).append({name: test.get(name) for name in ("id", "name", "line", "state", "message", "at", "seconds")})

    states = [test["state"] for test in known["tests"].values()]

    return {
        "key": tests["key"], "runner": tests["runner"]["id"], "title": tests["runner"]["title"], "folder": tests["folder"], "needs": tests["setup"]["needs"],
        "ready": all(item["met"] for item in tests["setup"]["needs"]), "found": known["found"], "running": running, "terminal": terminal.id if terminal else None,
        "covers_now": known["state"] is not None and known["state"] == now(),
        "counts": {state: states.count(state) for state in ("passed", "failed", "skipped", "none")},
        "errors": known["errors"],
        "files": [{"path": file, "tests": sorted(found, key=lambda test: (test["line"] or 0, test["name"]))} for file, found in sorted(by_file.items())],
    }


def listing(project):
    """Every set of tests, each test with how it last ended. The state of the files is only worked out when a set has run."""
    state = []

    def now():
        if not state:
            state.append(files_now(project))

        return state[0]

    return [shown(project, tests, now) for tests in found_in(project)]


def run(project, key, ids=None, files=None, failed=False):
    """Runs a set of tests in a terminal: all of it, or the tests and files named, or the ones that failed last time.
    Only tests and files this set is known to have are run, so nothing a page sends reaches the command line as it came.
    Returns the terminal."""
    tests = one(project, key)
    known = kept(project, key)

    if not all(item["met"] for item in tests["setup"]["needs"]):
        raise Refused(f"These tests cannot run: {next(item['name'] for item in tests['setup']['needs'] if not item['met']).lower()} is not so yet.")

    if known["terminal"]:
        try:
            if not terminals.find(project.id, known["terminal"]).ended:
                raise Refused("These tests are running already. Stop them from their terminal to start again.")
        except LookupError:
            pass

    if known["report"]:  # a run that ended and was never looked at
        take_report(project, tests, known)

    have_files = {*known["files"], *(test["file"] for test in known["tests"].values())}
    chosen = [known["tests"][wanted] for wanted in dict.fromkeys(ids or []) if wanted in known["tests"]]
    chosen_files = [file for file in dict.fromkeys(files or []) if file in have_files]

    if failed:
        chosen = [test for test in known["tests"].values() if test["state"] == "failed"]

        if not chosen:
            raise Refused("No test failed last time.")
    elif (ids or files) and not chosen and not chosen_files:
        raise Refused("Those tests are not known any more. Look for the tests again.")

    REPORTS.mkdir(parents=True, exist_ok=True)
    report = str(REPORTS / f"{uuid.uuid4().hex}.{tests['runner']['report']}")
    command = tests["runner"]["command"](tests["setup"], chosen, chosen_files, report)

    if len(command) > COMMAND_CHARS:  # too many to name one by one: their files are run instead, and then everything
        chosen, chosen_files = [], list(dict.fromkeys([*chosen_files, *(test["file"] for test in chosen)]))
        command = tests["runner"]["command"](tests["setup"], chosen, chosen_files, report)

        if len(command) > COMMAND_CHARS:
            chosen_files = []
            command = tests["runner"]["command"](tests["setup"], [], [], report)

    everything = not chosen and not chosen_files
    title = tests["runner"]["title"] + (f" ({tests['folder']})" if tests["folder"] else "")

    try:
        # CI is how a test runner is told nobody is watching: without it some wait for files to change and never end
        terminal = terminals.start(project, run=command, inside=tests["folder"], name=title if everything else f"{title}: {len(chosen) + len(chosen_files) or 'some'} chosen", settings={"CI": "1"})
    except terminals.Refused as error:
        raise Refused(str(error))

    known.update(terminal=terminal.id, report=report, all=everything, asked={test["id"] for test in chosen} if chosen and not chosen_files else None, state=files_now(project))

    return terminal


def told(found):
    """One set of tests as an agent is told of it: the count, then each failure with where it stopped and why."""
    counts = found["counts"]
    lines = [f"{found['title']}{' in ' + found['folder'] if found['folder'] else ''}: {counts['passed']} passed, {counts['failed']} failed, {counts['skipped']} skipped."]
    failures = [(file["path"], test) for file in found["files"] for test in file["tests"] if test["state"] == "failed"]

    for path, test in failures[:TOLD_FAILURES]:
        where = f"{found['folder'] + '/' if found['folder'] else ''}{path}"
        lines.append(f"\nFAILED {where}{':' + str(test['at']) if test['at'] else ''} {test['name']} (its id is {test['id']})\n{test['message']}")

    if len(failures) > TOLD_FAILURES:
        lines.append(f"\nAnd {len(failures) - TOLD_FAILURES} more failed.")

    lines += [f"\nCould not be run: {error['file'] or 'the tests'}\n{error['message']}" for error in found["errors"]]

    return "\n".join(lines)


def run_and_wait(project, key=None, ids=None, failed=False, seconds=WAIT_SECONDS, pause=0.5, clock=time.monotonic, wait=time.sleep):
    """Runs tests for an agent and waits for them, and says how each one that failed went. With no key, every set runs."""
    wanted = [tests["key"] for tests in found_in(project) if key is None or tests["key"] == key]

    if not wanted:
        return "Error: no tests were found in this project." if key is None else "Error: there is no such set of tests. Leave the set out to run every one."

    try:
        started = [run(project, one_key, ids=ids, failed=failed) for one_key in wanted]
    except (Refused, LookupError) as error:
        return f"Error: {error}"

    until = clock() + seconds

    while clock() < until and not all(terminal.ended for terminal in started):
        wait(pause)

    if not all(terminal.ended for terminal in started):
        return "The tests did not finish in time. They are still running in their terminal, where the owner can read them."

    return "\n\n".join(told(found) for found in listing(project) if found["key"] in wanted)


def agent_tools(engine, project_id):
    """Running the project's tests one at a time, for an agent that is putting a failure right."""
    from sqlalchemy.orm import Session

    from app.persistence.models import Project
    from app.runtime.types import Tool

    def run_tests(tests=None, only_failed=None):
        with Session(engine) as own:
            project = own.get(Project, project_id)

            if project is None:
                return "Error: the project is no longer open."

            if not tests:
                return run_and_wait(project, failed=bool(only_failed))

            ids = [str(test) for test in tests]
            holding = [found["key"] for found in listing(project) if any(test["id"] in ids for file in found["files"] for test in file["tests"])]

            if not holding:
                return "Error: none of those is the id of a test that is known. Run the tests without naming any to get the ids of the ones that fail."

            return "\n\n".join(run_and_wait(project, key=key, ids=ids) for key in holding)

    return [
        Tool(
            name="run_tests",
            description=(
                "Run the project's tests and get back how many passed and, for each that failed, where it stopped and why. Leave tests out to run every one, "
                "give the ids of tests to run only those (the ids are given with each failure), or set only_failed to run again the ones that failed last time. "
                "They run on the user's computer, in a terminal the user can read, so the user is asked first. Use it after you change code, and to check one failure you are putting right."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "tests": {"type": "array", "items": {"type": "string"}, "description": "The ids of the tests to run. Leave out to run every test."},
                    "only_failed": {"type": "boolean", "description": "Run again only the tests that failed last time."},
                },
            },
            function=run_tests,
            timeout=WAIT_SECONDS + 30,
            permission="run_command",
            needs_approval=True,  # they run on the owner's computer, and may be code the agent has just written
        ),
    ]


def in_use(project):
    return bool(found_in(project))
