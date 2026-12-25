"""What in a project can be run as a server, whether it is ready to run, and running it.

Nothing here is tied to one project or one stack. A project is looked through for the files each kind of server is
known by, in its own folder and the folders straight under it, and for each one found the page is told what it needs
before it can start and whether each need is met. The kinds are the tables below: a new one is a new row. Whatever
those do not find, the owner adds as a command of their own, kept with the project.

A server runs as a terminal that the owner can watch, so what it prints is in the terminal panel like anything else.
Its address is read from what it prints, which is how the page knows where to look at it."""
import json
import os
import re
import shutil
import logging
import socket
import subprocess
import threading
import time
from types import SimpleNamespace
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from app.runtime import store, terminals
from app.runtime.projects import NOT_SEARCHED

MOST_FOLDERS = 40  # folders under the project that are looked in
MOST_OWN = 20
CHECK_SECONDS = 15  # the longest a check that has to run something may take
ANSWER_SECONDS = 2  # how long an address on this computer is given to answer
ANSWERS_KEPT_SECONDS = 3  # a running server is not asked whether it answers sooner than this
SET_UP_SECONDS = 900  # how long a new project's set-up is waited for before its servers are proved
PROVE_NEW_PROJECTS = True  # a new project's servers are proved once it is set up
PROVE_SECONDS = 45  # how long a server is given to start and answer when it is being proved
LAST_LINES = 12  # how much of what a server printed is kept with a proof that failed
CHECKS_KEPT_SECONDS = 5  # a check that ran something is not run again sooner than this
ADDRESS = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\])(?::\d+)?[^\s\x1b\"'<>)]*")
DRAWING = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")  # what a terminal is told about colour and position, which is not text

# JavaScript: the scripts a server is started by, in the order they are tried, the program that installs packages by
# the file it leaves behind, and the name shown for it by what it is built with
NODE_SCRIPTS = ("dev", "start", "serve")
NODE_MANAGERS = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"), ("bun.lock", "bun"))
NODE_NAMES = (("next", "Next.js"), ("nuxt", "Nuxt"), ("@angular/core", "Angular"), ("@sveltejs/kit", "SvelteKit"), ("svelte", "Svelte"), ("vue", "Vue"), ("react", "React"), ("express", "Express"))

# Python: where a server's first file is looked for, and each kind by the words that give it away. In `start`, {python}
# is the project's own Python, {module} the file as Python names it, {app} the name the server is kept under in that
# file and {port} a port that is free
PYTHON_FILES = ("main.py", "app.py", "server.py", "manage.py", "app/main.py", "src/main.py")
PYTHON_KINDS = (
    {"name": "FastAPI", "made_by": re.compile(r"^(\w+)\s*=\s*FastAPI\(", re.M), "needs": ("fastapi", "uvicorn"), "start": "{python} -m uvicorn {module}:{app} --reload --port {port}"},
    {"name": "Flask", "made_by": re.compile(r"^(\w+)\s*=\s*Flask\(", re.M), "needs": ("flask",), "start": "{python} -m flask --app {module}:{app} run --debug --port {port}"},
    {"name": "Django", "made_by": re.compile(r"(DJANGO_SETTINGS_MODULE)"), "needs": ("django",), "start": "{python} manage.py runserver {port}"},
)
PYTHON_HOMES = (".venv", "venv", "env")  # folders a project keeps its own Python in
PROGRAM_ENDINGS = (".cmd", ".exe", ".ps1", ".bat") if os.name == "nt" else ("",)  # how a package's program is named where this computer can start it. On Windows one with no ending was put there for another system

LOG = logging.getLogger("uvicorn.error")

running = {}  # (project id, server key) -> (the id of the terminal it has, whether that is the server itself or something being set up for it)
checked = {}  # (python, modules) -> (when, whether they could all be imported)
proved = {}  # (project id, server key) -> what was found the last time it was proved: whether it started and answered, and what it printed if not


class Refused(Exception):
    """It could not be done, with a reason the page can show."""


def need(name, met, fix=None):
    """One thing a server needs before it can start. fix is a command that would meet it, when there is one."""
    return {"name": name, "met": bool(met), "fix": None if met else fix}


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))

        return probe.getsockname()[1]


def programs_of(package, name):
    """The programs a package gives a project to run, by the names they are run by."""
    offered = package.get("bin") or {}

    return {name.rsplit("/", 1)[-1]} if isinstance(offered, str) else set(offered) if isinstance(offered, dict) else set()


def node_packages_usable(folder, uses, line):
    """Whether a Node project's packages are there to be used, not only whether the folder for them is. Each package it
    names has to be in it, and when its script starts with a program one of those packages gives, that program has to be
    one this computer can start. Packages installed on another system, as inside a container, fail that: they are all
    there, and nothing in them runs here."""
    home = folder / "node_modules"

    try:
        if not home.is_dir():
            return False

        offered = set()

        for name in uses:
            offered |= programs_of(json.loads((home / name / "package.json").read_text(encoding="utf-8")), name)

        program = (line.split() or [""])[0]

        return program not in offered or any((home / ".bin" / f"{program}{ending}").exists() for ending in PROGRAM_ENDINGS)
    except (OSError, ValueError, AttributeError, TypeError):
        return False  # a package that is named and cannot be read is not installed


def node_packages(folder, uses, line, clock=time.monotonic):
    """node_packages_usable, asked at most once in a while for each project, since the page looks every few seconds."""
    if not uses:
        return True

    key = ("node", str(folder), line)
    when, answer = checked.get(key, (None, None))

    if when is None or clock() - when > CHECKS_KEPT_SECONDS:
        answer = node_packages_usable(folder, uses, line)
        checked[key] = (clock(), answer)

    return answer


def node_server(folder):
    try:
        package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        scripts, uses = package.get("scripts") or {}, {**(package.get("dependencies") or {}), **(package.get("devDependencies") or {})}
    except (OSError, ValueError, AttributeError, TypeError):
        return None

    script = next((name for name in NODE_SCRIPTS if name in scripts), None)

    if script is None:
        return None

    manager = next((program for file, program in NODE_MANAGERS if (folder / file).exists()), "npm")

    return {
        "name": next((shown for package_name, shown in NODE_NAMES if package_name in uses), "Node"),
        "command": f"{manager} run {script}",
        "needs": [
            need(f"{manager} is installed", shutil.which(manager)),
            need("Its packages are installed", node_packages(folder, uses, str(scripts[script])), f"{manager} install"),
        ],
    }


def own_python(folder, project, run_from=None):
    """The Python a project keeps for itself, in this folder or at the top of the project, as a path from the folder its
    command runs in, which is this folder unless another is given. Without one it is the Python on this computer."""
    for home in (folder, project):
        for kept in PYTHON_HOMES:
            for inside in ("Scripts/python.exe", "bin/python"):
                if (home / kept / inside).is_file():
                    found = os.path.relpath(home / kept / inside, run_from or folder)

                    return (f'"{found}"' if " " in found else found), str(home / kept / inside)

    on_computer = shutil.which("python") or shutil.which("python3")

    return ("python" if shutil.which("python") else "python3"), on_computer


def can_import(python, modules, clock=time.monotonic):
    """Whether this Python has these packages. It has to be asked, which takes a moment, so the answer is kept briefly."""
    key = (python, modules)
    when, answer = checked.get(key, (None, None))

    if when is None or clock() - when > CHECKS_KEPT_SECONDS:
        try:
            answer = subprocess.run([python, "-c", f"import {', '.join(modules)}"], capture_output=True, timeout=CHECK_SECONDS).returncode == 0
        except (OSError, subprocess.SubprocessError):
            answer = False

        checked[key] = (clock(), answer)

    return answer


REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
ASK_INSTALLED = (
    "import sys, importlib.metadata as m\n"
    "missing = []\n"
    "for name in sys.argv[1:]:\n"
    "    try: m.version(name)\n"
    "    except m.PackageNotFoundError: missing.append(name)\n"
    "print(' '.join(missing))"
)


def listed_packages(file):
    """The packages a requirements file names, without versions, comments, options or lines that point somewhere else."""
    try:
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ()

    found = [REQUIREMENT.match(line.split("#", 1)[0]) for line in lines if not line.lstrip().startswith(("-", "#", "git+", "http"))]

    return tuple(dict.fromkeys(match.group(1) for match in found if match))[:200]


def missing_packages(python, names, clock=time.monotonic):
    """Which of these packages this Python does not have, asked of the Python itself and kept briefly. None when it
    could not be asked."""
    if not names:
        return ()

    key = ("has", python, names)
    when, answer = checked.get(key, (None, None))

    if when is None or clock() - when > CHECKS_KEPT_SECONDS:
        try:
            done = subprocess.run([python, "-c", ASK_INSTALLED, *names], capture_output=True, timeout=CHECK_SECONDS)
            answer = tuple(done.stdout.decode("utf-8", "replace").split()) if done.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            answer = None

        checked[key] = (clock(), answer)

    return answer


def python_server(folder, project):
    for file in PYTHON_FILES:
        try:
            text = (folder / file).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        for kind in PYTHON_KINDS:
            made = kind["made_by"].search(text)

            if made is None:
                continue

            python, real = own_python(folder, project)
            listed = (folder / "requirements.txt").is_file()
            install = store.install_listed_into(python, real is not None and Path(real).parent.parent.name in PYTHON_HOMES) if listed else f"{python} -m pip install {' '.join(kind['needs'])}"
            # Every package the project itself lists has to be there, not only the ones any server of this kind needs:
            # one missing, and the server starts and then stops at the first file that imports it
            lacking = missing_packages(real, listed_packages(folder / "requirements.txt")) if real and listed else ()
            ready = bool(real) and can_import(real, kind["needs"]) and not lacking
            module = file[:-3].replace("/", ".")
            # A file that imports its own folder by name, as in "from backend.config import settings", only runs from
            # the folder above, as backend.main. Started from inside its folder it stops at that import
            rooted = folder != project and re.search(rf"^\s*(?:from|import)\s+{re.escape(folder.name)}(?:[.\s,]|$)", text, re.M)

            if rooted:
                python, module = own_python(folder, project, run_from=project)[0], f"{folder.name}.{module}"

            return {
                "name": kind["name"],
                "command": kind["start"].format(python=python, module=module, app=made.group(1), port="{port}"),
                **({"runs_in": ""} if rooted else {}),  # the folder the command is run in, when it is not the one the server was found in
                "needs": [
                    need("Python is installed", real),
                    need("Its packages are installed" if ready or not lacking else f"Its packages are installed (missing: {', '.join(lacking[:6])}{' and more' if len(lacking) > 6 else ''})", ready, install if real else None),
                ],
            }

    return None


KINDS = (lambda folder, project: node_server(folder), python_server)  # every way of finding a server. Each is given a folder and says what it found there


def places(project_folder):
    """The project's own folder and the folders straight under it, which is where a project keeps its servers."""
    try:
        under = sorted(entry for entry in project_folder.iterdir() if entry.is_dir() and entry.name not in NOT_SEARCHED and not entry.name.startswith("."))
    except OSError:
        under = []

    return [project_folder, *under[:MOST_FOLDERS]]


def found_in(project):
    """Every server the project has: the ones found by their files, then the owner's own."""
    top = Path(project.path)
    servers = []

    for folder in places(top) if top.is_dir() else []:
        for find in KINDS:
            server = find(folder, top)

            if server:
                inside = "" if folder == top else folder.name
                servers.append({"key": f"{server['name']}:{inside}", "folder": inside, "own": False, **server})

    for number, own in enumerate(project.servers or []):
        servers.append({"key": f"own:{number}", "name": own["name"], "folder": own["folder"], "command": own["command"], "own": True, "needs": [
            need("Its folder is in the project", (top / own["folder"]).is_dir()),
        ]})

    return servers


def address_in(text):
    """The first address of this computer in what a server printed, as a browser on this computer reaches it."""
    found = ADDRESS.search(DRAWING.sub("", text))

    return found.group(0).rstrip(".,").replace("0.0.0.0", "localhost") if found else None


class NoFollowing(urllib.request.HTTPRedirectHandler):
    """A page that sends its visitor elsewhere is not followed there: only this computer is ever asked."""

    def redirect_request(self, *args, **kwargs):
        return None


ASKER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoFollowing)  # straight to this computer, through nothing set up for the internet
THIS_COMPUTER = ("localhost", "127.0.0.1", "0.0.0.0", "::1")
NEVER_INSIDE = ("deny", "sameorigin")  # what a page says when it will not be shown inside another site's page


def ways_to(address):
    """The same address by each way this computer can be named. "localhost" is two places, an old one and a new one, and
    a server listens at whichever its maker chose: Vite on Windows takes the new one, most others the old. A browser
    tries both, so this does too."""
    for name in ("//localhost", "//0.0.0.0"):
        if name + ":" in address or address.endswith(name) or name + "/" in address:
            return [address.replace(name, other, 1) for other in ("//127.0.0.1", "//[::1]")]

    return [address]


def answering(address, seconds=ANSWER_SECONDS):
    """How an address on this computer answers, so the live view can say why it shows nothing: whether anything answers
    there at all, what it answered, and whether the page lets itself be shown inside another page. A browser says the
    same few words for all three."""
    try:
        asked = urllib.parse.urlsplit(address)
        here = asked.scheme in ("http", "https") and asked.hostname in THIS_COMPUTER and asked.username is None and asked.port != 0
    except ValueError:
        here = False

    if not here:  # the name is read the way the request will read it, so a name that only starts like this computer's does not pass
        raise Refused("Only an address on this computer can be looked at.")

    status = said = None

    for tried in ways_to(address):
        try:
            with ASKER.open(urllib.request.Request(tried, method="GET"), timeout=seconds) as reply:
                status, said = reply.status, reply.headers
        except urllib.error.HTTPError as error:  # it answered, with something other than a page
            status, said = error.code, error.headers
        except (OSError, ValueError):
            continue

        break

    if status is None:
        return {"answers": False, "status": None, "shows_inside": False}

    inside = (said.get("X-Frame-Options") or "").strip().lower() not in NEVER_INSIDE and "frame-ancestors" not in (said.get("Content-Security-Policy") or "").lower()

    return {"answers": True, "status": status, "shows_inside": inside}


def terminal_of(project, key):
    terminal_id, doing = running.get((project.id, key), (None, None))

    try:
        return terminals.find(project.id, terminal_id), doing
    except LookupError:
        running.pop((project.id, key), None)

        return None, None


def answers_now(address, clock=time.monotonic):
    """Whether a running server's address answers, asked at most once in a while. A server can be up with nothing in it:
    one that reloads on a change keeps running after the code it loads has failed, and only this tells the two apart."""
    key = ("answers", address)
    when, answer = checked.get(key, (None, None))

    if when is None or clock() - when > ANSWERS_KEPT_SECONDS:
        try:
            answer = answering(address, seconds=1)["answers"]
        except Refused:
            answer = True  # not an address that can be asked, so nothing is claimed about it

        checked[key] = (clock(), answer)

    return answer


def light(server, state, code, answers=None):
    """One colour for a server, the way a traffic light says it: green for ready or running, amber when something it
    needs can be put right with one command or is being put right now, or when it is running and nothing answers at its
    address, red when it cannot start or it stopped with an error."""
    if state in ("running", "setting up"):
        return "green" if state == "running" and answers is not False else "amber"

    if state == "ended" and code not in (0, None):
        return "red"

    if all(item["met"] for item in server["needs"]):
        return "green"

    return "amber" if all(item["met"] or item["fix"] for item in server["needs"]) else "red"


def listing(project):
    """Every server of the project with whether it is ready, whether it is running, and where."""
    shown = []

    for server in found_in(project):
        terminal, doing = terminal_of(project, server["key"])
        state = "stopped" if terminal is None else "ended" if terminal.ended else doing
        code = terminal.code if terminal is not None and terminal.ended else None

        address = address_in(terminal.text()) if state == "running" else None
        answers = answers_now(address) if address else None  # None until it has said where it is

        shown.append({
            **server, "state": state, "code": code, "terminal": terminal.id if terminal else None,
            "address": address, "answers": answers, "proof": proved.get((project.id, server["key"])),
            "ready": all(item["met"] for item in server["needs"]), "light": light(server, state, code, answers),
        })

    return shown


def one(project, key):
    server = next((server for server in found_in(project) if server["key"] == key), None)

    if server is None:
        raise LookupError("Server not found")

    return server


def stop(project, key):
    terminal, _ = terminal_of(project, key)

    if terminal is not None:
        terminals.close(terminal)

    running.pop((project.id, key), None)


def run(project, key, command, name, doing="running", inside=None):
    stop(project, key)  # one of each at a time: starting again is how it is restarted

    try:
        terminal = terminals.start(project, run=command, inside=one(project, key)["folder"] if inside is None else inside, name=name)
    except terminals.Refused as error:
        raise Refused(str(error))

    running[(project.id, key)] = (terminal.id, doing)

    return terminal


def start(project, key):
    """Starts a server, or starts it again if it is running. One that is not ready is not started."""
    server = one(project, key)

    if not all(item["met"] for item in server["needs"]):
        raise Refused(f"{server['name']} is not ready to start: {next(item['name'] for item in server['needs'] if not item['met']).lower()} is not so yet.")

    return run(project, key, server["command"].replace("{port}", str(free_port())), label(server), inside=server.get("runs_in"))


def last_lines(terminal):
    """The last of what a terminal printed, as plain lines, which is where a server says why it failed."""
    lines = [line.rstrip() for line in DRAWING.sub("", terminal.text()).replace("\r", "").split("\n")]

    return "\n".join([line for line in lines if line][-LAST_LINES:])


def prove(project, seconds=None, pause=0.5, clock=time.monotonic, wait=time.sleep):
    """Starts every server of the project that is not running, waits for each to answer at its address, and stops the
    ones it started. What it found is kept for each and returned: the point is to learn that a project does not start
    when it is made or opened, and not later, in the middle of other work. A server that is not ready is not started,
    and is told with what it lacks."""
    seconds = PROVE_SECONDS if seconds is None else seconds
    found = []

    for server in listing(project):
        key, proof = server["key"], None

        if server["state"] == "running":
            proof = {"answered": server["answers"] is True, "address": server["address"], "why": None if server["answers"] else "It is running, and nothing answers at its address."}
        elif not server["ready"]:
            proof = {"answered": False, "address": None, "why": f"Not started: {next(item['name'] for item in server['needs'] if not item['met']).lower()} is not so yet."}
        else:
            terminal = start(project, key)
            until, address, answered = clock() + seconds, None, False

            while clock() < until and not terminal.ended and not answered:
                wait(pause)
                address = address or address_in(terminal.text())
                answered = bool(address) and answering(address, seconds=1)["answers"]

            why = None if answered else last_lines(terminal) or ("It stopped without printing anything." if terminal.ended else f"It printed nothing in {seconds} seconds.")
            proof = {"answered": answered, "address": address, "why": why}
            stop(project, key)

        proved[(project.id, key)] = proof
        found.append({"key": key, "name": label(server), **proof})

    return found


def prove_once_set_up(project, terminal, seconds=SET_UP_SECONDS, pause=1.0):
    """Proves a project's servers as soon as the terminal that sets the project up has finished well, without anyone
    waiting on it. This is what makes a project that does not start known the moment it is made. What it finds shows
    with each server."""
    made = SimpleNamespace(id=project.id, path=project.path, servers=list(project.servers or []))  # the session the project came from will be gone by then

    def work():
        until = time.monotonic() + seconds

        while terminal is not None and not terminal.ended and time.monotonic() < until:
            time.sleep(pause)

        try:
            if terminal is None or (terminal.ended and terminal.code == 0):
                prove(made)
        except Exception:
            LOG.exception("Could not prove the servers of a new project")

    worker = threading.Thread(target=work, daemon=True, name="prove-new-project")
    worker.start()

    return worker


def fix(project, key, name):
    """Runs the command that meets one of a server's needs, in a terminal the owner can watch."""
    server = one(project, key)
    wanted = next((item for item in server["needs"] if item["name"] == name and item["fix"]), None)

    if wanted is None:
        raise Refused("There is nothing to put right there.")

    checked.clear()  # what was true before this ran may not be after it

    return run(project, key, wanted["fix"], f"Setting up {label(server)}", doing="setting up")


def label(server):
    return f"{server['name']} ({server['folder']})" if server["folder"] else server["name"]


def set_own(session, project, servers):
    """Sets the owner's own servers for a project: the whole list, replacing the one before."""
    if len(servers) > MOST_OWN:
        raise Refused(f"That is more than {MOST_OWN} servers of your own.")

    top = Path(project.path).resolve()
    kept = []

    for server in servers:
        folder = server["folder"].strip().replace("\\", "/").strip("/")
        name, command = server["name"].strip(), server["command"].strip()

        if not name or not command:
            raise Refused("A server needs a name and the command that starts it.")

        if not (top / folder).resolve().is_relative_to(top) or not (top / folder).is_dir():
            raise Refused(f"{folder or 'That folder'} is not a folder in the project.")

        kept.append({"name": name, "folder": folder, "command": command})

    for key in [key for key in running if key[0] == project.id and key[1].startswith("own:")]:
        stop(project, key[1])  # their numbers are about to mean something else

    project.servers = kept
    session.commit()


def stop_all(project):
    for key in [key for key in running if key[0] == project.id]:
        stop(project, key[1])
