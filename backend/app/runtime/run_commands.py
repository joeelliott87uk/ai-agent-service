"""Running things in a project: the file that is open, and commands kept to run again.

A file is run by its kind, which is a row in FILES: what its name ends in and the command that runs it. The commands
offered are found the way servers are, by the project's files: each script in a package.json, and a Python project's
usual first files. The owner adds their own beside them. Everything runs in a terminal the owner can read, in the
folder it belongs to, and running the same thing again takes over its terminal instead of opening another.
"""
import json
import re
import shutil
from pathlib import Path

from app.runtime import terminals
from app.runtime.servers import NODE_MANAGERS, Refused, own_python, places

MOST_OWN = 30
PYTHON_STARTS = ("main.py", "app.py", "manage.py", "run.py", "train.py")  # the files a Python project is usually started from
# A path that can go inside double quotes on a command line, on Windows and elsewhere, and be read as itself
PLAIN = re.compile(r"[^\"%$`!\r\n]*")

# How a file is run, by what its name ends in. {file} is the file, quoted, from the top of the project, and {python} is
# the project's own Python when it has one. needs is the program that must be on this computer
FILES = (
    {"ends": (".py",), "command": "{python} {file}", "needs": None},
    {"ends": (".js", ".mjs", ".cjs"), "command": "node {file}", "needs": "node"},
    {"ends": (".ts", ".mts", ".tsx"), "command": "npx --yes tsx {file}", "needs": "npx"},
    {"ends": (".sh",), "command": "bash {file}", "needs": "bash"},
    {"ends": (".ps1",), "command": "powershell -ExecutionPolicy Bypass -File {file}", "needs": "powershell"},
    {"ends": (".go",), "command": "go run {file}", "needs": "go"},
    {"ends": (".rb",), "command": "ruby {file}", "needs": "ruby"},
    {"ends": (".php",), "command": "php {file}", "needs": "php"},
)

last = {}  # (project id, key) -> the terminal it last ran in


def kind_of(path):
    return next((kind for kind in FILES if path.lower().endswith(kind["ends"])), None)


def runs_files():
    """What a file's name can end in for it to be run, for the page to know when to offer it."""
    return [end for kind in FILES for end in kind["ends"]]


def node_scripts(folder, top):
    try:
        scripts = json.loads((folder / "package.json").read_text(encoding="utf-8")).get("scripts") or {}
    except (OSError, ValueError, AttributeError, TypeError):
        return []

    manager = next((program for file, program in NODE_MANAGERS if (folder / file).exists()), "npm")

    return [{"name": name, "command": f"{manager} run {name}"} for name, script in scripts.items() if isinstance(script, str) and re.fullmatch(r"[A-Za-z0-9:_.-]+", name)]


def python_starts(folder, top):
    python, _ = own_python(folder, top)

    return [{"name": file, "command": f"{python} {file}"} for file in PYTHON_STARTS if (folder / file).is_file()]


KINDS = (node_scripts, python_starts)  # every way of finding commands worth running. Each is given a folder and lists what it found there


def found_in(project):
    """Every command the project has to run: the ones found by its files, then the owner's own."""
    top = Path(project.path)
    found = []

    for folder in places(top) if top.is_dir() else []:
        for find in KINDS:
            inside = "" if folder == top else folder.name
            found += [{"key": f"{command['name']}:{inside}", "folder": inside, "own": False, **command} for command in find(folder, top)]

    found += [{"key": f"own:{number}", "own": True, **own} for number, own in enumerate(project.runs or [])]

    return found


def listing(project):
    return {"commands": found_in(project), "files": runs_files()}


def set_own(session, project, commands):
    """Sets the owner's own commands for a project: the whole list, replacing the one before."""
    if len(commands) > MOST_OWN:
        raise Refused(f"That is more than {MOST_OWN} commands of your own.")

    top = Path(project.path).resolve()
    kept = []

    for command in commands:
        folder = command["folder"].strip().replace("\\", "/").strip("/")
        name, line = command["name"].strip(), command["command"].strip()

        if not name or not line:
            raise Refused("A command needs a name and what it runs.")

        if not (top / folder).resolve().is_relative_to(top) or not (top / folder).is_dir():
            raise Refused(f"{folder or 'That folder'} is not a folder in the project.")

        kept.append({"name": name, "folder": folder, "command": line})

    project.runs = kept
    session.commit()


def started(project, key, command, name, inside):
    """Runs a command in a terminal of its own. What ran under the same key before is closed first, so running a thing
    again does not fill the panel with its old terminals."""
    before = last.pop((project.id, key), None)

    if before:
        try:
            terminals.close(terminals.find(project.id, before))
        except LookupError:
            pass

    try:
        terminal = terminals.start(project, run=command, inside=inside, name=name)
    except terminals.Refused as error:
        raise Refused(str(error))

    last[(project.id, key)] = terminal.id

    return terminal


def start(project, key):
    command = next((found for found in found_in(project) if found["key"] == key), None)

    if command is None:
        raise LookupError("Command not found")

    return started(project, key, command["command"], f"{command['name']} ({command['folder']})" if command["folder"] else command["name"], command["folder"])


def file_command(project, path):
    """The command that runs one file of the project, from the top of the project, or Refused with why it cannot be run."""
    top = Path(project.path).resolve()
    path = path.strip().replace("\\", "/").lstrip("/")
    file = (top / path).resolve()

    if not file.is_relative_to(top) or not file.is_file():
        raise Refused("That file is not in the project.")

    kind = kind_of(path)

    if kind is None:
        raise Refused(f"There is no way set up to run a file whose name ends in {file.suffix or 'nothing'}.")

    if kind["needs"] and not shutil.which(kind["needs"]):
        raise Refused(f"{kind['needs']} is needed to run that file, and it is not on this computer.")

    if not PLAIN.fullmatch(path):
        raise Refused("That file's name has a character in it that a command line would read as something else.")

    return kind["command"].replace("{python}", own_python(file.parent, top, run_from=top)[0]).replace("{file}", f'"{path}"')


def start_file(project, path):
    path = path.strip().replace("\\", "/").lstrip("/")  # one way of writing it, so the same file is the same run
    command = file_command(project, path)

    return started(project, f"file:{path}", command, f"Run {Path(path).name}", "")
