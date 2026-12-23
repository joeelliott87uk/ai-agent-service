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
import socket
import subprocess
import time
from pathlib import Path

from app.runtime import terminals
from app.runtime.projects import NOT_SEARCHED

MOST_FOLDERS = 40  # folders under the project that are looked in
MOST_OWN = 20
CHECK_SECONDS = 15  # the longest a check that has to run something may take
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

running = {}  # (project id, server key) -> (the id of the terminal it has, whether that is the server itself or something being set up for it)
checked = {}  # (python, modules) -> (when, whether they could all be imported)


class Refused(Exception):
    """It could not be done, with a reason the page can show."""


def need(name, met, fix=None):
    """One thing a server needs before it can start. fix is a command that would meet it, when there is one."""
    return {"name": name, "met": bool(met), "fix": None if met else fix}


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))

        return probe.getsockname()[1]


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
            need("Its packages are installed", (folder / "node_modules").is_dir() or not uses, f"{manager} install"),
        ],
    }


def own_python(folder, project):
    """The Python a project keeps for itself, in this folder or at the top of the project, as a path from this folder.
    Without one it is the Python on this computer."""
    for home in (folder, project):
        for kept in PYTHON_HOMES:
            for inside in ("Scripts/python.exe", "bin/python"):
                if (home / kept / inside).is_file():
                    found = os.path.relpath(home / kept / inside, folder)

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
            install = f"{python} -m pip install -r requirements.txt" if listed else f"{python} -m pip install {' '.join(kind['needs'])}"

            return {
                "name": kind["name"],
                "command": kind["start"].format(python=python, module=file[:-3].replace("/", "."), app=made.group(1), port="{port}"),
                "needs": [
                    need("Python is installed", real),
                    need("Its packages are installed", real and can_import(real, kind["needs"]), install if real else None),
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


def terminal_of(project, key):
    terminal_id, doing = running.get((project.id, key), (None, None))

    try:
        return terminals.find(project.id, terminal_id), doing
    except LookupError:
        running.pop((project.id, key), None)

        return None, None


def light(server, state, code):
    """One colour for a server, the way a traffic light says it: green for ready or running, amber when something it
    needs can be put right with one command or is being put right now, red when it cannot start or it stopped with an
    error."""
    if state in ("running", "setting up"):
        return "green" if state == "running" else "amber"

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

        shown.append({
            **server, "state": state, "code": code, "terminal": terminal.id if terminal else None,
            "address": address_in(terminal.text()) if state == "running" else None,
            "ready": all(item["met"] for item in server["needs"]), "light": light(server, state, code),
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


def run(project, key, command, name, doing="running"):
    stop(project, key)  # one of each at a time: starting again is how it is restarted

    try:
        terminal = terminals.start(project, run=command, inside=one(project, key)["folder"], name=name)
    except terminals.Refused as error:
        raise Refused(str(error))

    running[(project.id, key)] = (terminal.id, doing)

    return terminal


def start(project, key):
    """Starts a server, or starts it again if it is running. One that is not ready is not started."""
    server = one(project, key)

    if not all(item["met"] for item in server["needs"]):
        raise Refused(f"{server['name']} is not ready to start: {next(item['name'] for item in server['needs'] if not item['met']).lower()} is not so yet.")

    return run(project, key, server["command"].replace("{port}", str(free_port())), label(server))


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
