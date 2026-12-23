"""Starting a project from nothing: a new folder, with the files of a chosen stack in it and its packages installed, so
that when its window opens there is nothing left to set up.

A stack is a row in the table below: the files it starts with and the commands that finish it. One stack can be made of
others, each in a folder of its own, which is how a front end and a back end are started together. Whatever the table
does not have, the owner adds as a stack of their own, a name and its commands, and it is offered beside the rest.

The commands run in a terminal in the new project, so the owner watches them and answers anything they ask."""
import re
import shutil
import subprocess
from pathlib import Path

from sqlalchemy import select

from app.persistence.models import Setting, now
from app.runtime import folders, projects, terminals
from app.runtime.code_settings import owned

SETTING = "new_projects"
MOST_OWN = 30
MOST_STEPS = 20
NAME = re.compile(r"[^\\/:*?\"<>|\x00-\x1f]{1,80}")  # what every computer takes as the name of a folder
NOT_NAMES = {".", "..", "con", "prn", "aux", "nul"}

FASTAPI_MAIN = '''from fastapi import FastAPI

app = FastAPI()


@app.get("/")
def home():
    return {"status": "ok"}
'''
PYTHON_IGNORED = ".venv/\n__pycache__/\n*.pyc\n.env\n"

# In a step, {python} is the Python on this computer and {venv} is the project's own, once it has been made
BUILT_IN = (
    {"name": "React", "about": "A React app in TypeScript, built with Vite.", "needs": ("npm",),
     "steps": ("npm create --yes vite@latest . -- --template react-ts --no-interactive", "npm install")},
    {"name": "Vue", "about": "A Vue app in TypeScript, built with Vite.", "needs": ("npm",),
     "steps": ("npm create --yes vite@latest . -- --template vue-ts --no-interactive", "npm install")},
    {"name": "Next.js", "about": "A Next.js app with its standard choices. The folder's name must be in small letters.", "needs": ("npm",),
     "steps": ("npx --yes create-next-app@latest . --yes",)},
    {"name": "FastAPI", "about": "A FastAPI server with its own Python and packages.", "needs": ("{python}",),
     "files": {"main.py": FASTAPI_MAIN, "requirements.txt": "fastapi\nuvicorn[standard]\n", ".gitignore": PYTHON_IGNORED},
     "steps": ("{python} -m venv .venv", "{venv} -m pip install -r requirements.txt")},
    {"name": "Python", "about": "A Python project with its own Python, ready for packages.", "needs": ("{python}",),
     "files": {"main.py": 'print("Hello")\n', "requirements.txt": "", ".gitignore": PYTHON_IGNORED},
     "steps": ("{python} -m venv .venv",)},
    {"name": "React and FastAPI", "about": "A React front end and a FastAPI back end, each in its own folder.", "parts": (("frontend", "React"), ("backend", "FastAPI"))},
    {"name": "Empty", "about": "Just the folder."},
)


class Refused(Exception):
    """It could not be done, with a reason the page can show."""


def python():
    return "python" if shutil.which("python") else "python3"


def filled(text):
    venv = ".venv\\Scripts\\python.exe" if terminals.WINDOWS else ".venv/bin/python"

    return text.replace("{python}", python()).replace("{venv}", venv)


def saved(session, owner_id):
    row = session.scalar(select(Setting).where(owned(owner_id), Setting.name == SETTING))

    return row, dict(row.value) if row else {}


def keep(session, owner_id, **changed):
    row, value = saved(session, owner_id)

    if row is None:
        row = Setting(owner_id=owner_id, name=SETTING, value={})
        session.add(row)

    row.value = {**value, **changed}
    row.updated_at = now()
    session.commit()


def every(session, owner_id):
    """Every stack by name: the owner's own first, so one of theirs can stand in for one of the table's."""
    own = [{"name": stack["name"], "about": "One of your own.", "steps": tuple(stack["steps"]), "own": True} for stack in saved(session, owner_id)[1].get("own", [])]
    found = {}

    for stack in [*own, *BUILT_IN]:
        found.setdefault(stack["name"], stack)

    return found


def parts_of(stack, stacks):
    """A stack as the folders it fills, each with its files and its commands."""
    if "parts" in stack:
        return [(folder, stacks[name]) for folder, name in stack["parts"] if name in stacks]

    return [("", stack)]


def missing(stack, stacks):
    """The programs a stack needs that are not on this computer."""
    needed = {filled(program) for _, part in parts_of(stack, stacks) for program in part.get("needs", ())}

    return sorted(program for program in needed if not shutil.which(program))


def home(session, owner_id):
    """Where new projects go: the folder chosen last time, or beside the project that was opened last."""
    chosen = saved(session, owner_id)[1].get("home")

    if chosen and Path(chosen).is_dir():
        return chosen

    newest = next(iter(projects.of(session, owner_id)), None)

    return str(Path(newest.path).parent) if newest and Path(newest.path).parent.is_dir() else None


def offered(session, owner_id):
    stacks = every(session, owner_id)

    return {
        "home": home(session, owner_id),
        "stacks": [{"name": stack["name"], "about": stack["about"], "own": stack.get("own", False), "steps": list(stack.get("steps", ())), "missing": missing(stack, stacks)} for stack in stacks.values()],
    }


def set_own(session, owner_id, own):
    """Sets the owner's own stacks: the whole list, replacing the one before."""
    kept = []

    for stack in own:
        name, steps = stack["name"].strip(), [step.strip() for step in stack["steps"] if step.strip()]

        if not name:
            raise Refused("A stack needs a name.")

        if len(steps) > MOST_STEPS:
            raise Refused(f"That is more than {MOST_STEPS} commands for one stack.")

        kept.append({"name": name, "steps": steps})

    if len({stack["name"] for stack in kept}) != len(kept):
        raise Refused("Two of your stacks have the same name.")

    keep(session, owner_id, own=kept)


def command_for(stack, stacks):
    """Everything a stack runs, as one line that stops at the first thing that fails."""
    lines = []

    for folder, part in parts_of(stack, stacks):
        steps = [filled(step) for step in part.get("steps", ())]

        if steps:
            lines.append(" && ".join([f"cd {folder}", *steps, "cd .."] if folder else steps))

    return " && ".join(lines)


def create(session, owner_id, name, stack_name, where, git=True):
    """Makes the folder, puts the stack's files in it, opens it as a project and starts its commands. Returns the project
    and the terminal the commands run in, or None for that when there are none."""
    stacks = every(session, owner_id)
    stack = stacks.get(stack_name)
    name = (name or "").strip()

    if stack is None:
        raise Refused("That stack is not one of the ones offered.")

    if not NAME.fullmatch(name) or name.lower() in NOT_NAMES or name.endswith((" ", ".")):
        raise Refused("That cannot be the name of a folder. Leave out \\ / : * ? \" < > | and do not end it with a dot.")

    absent = missing(stack, stacks)

    if absent:
        raise Refused(f"{stack['name']} needs {' and '.join(absent)}, which {'is' if len(absent) == 1 else 'are'} not on this computer.")

    try:
        parent = Path((where or "").strip()).expanduser()
        inside = parent.is_absolute() and parent.resolve(strict=True).is_dir()
    except (OSError, RuntimeError):
        inside = False

    if not inside:
        raise Refused("Choose the folder your projects are kept in. It has to be there already.")

    folder = parent.resolve() / name

    if folder.exists():
        raise Refused(f"There is already a {name} in {parent}.")

    try:
        folder.mkdir()
    except OSError as error:
        raise Refused(f"The folder could not be made: {error}")

    try:
        project = projects.open_folder(session, owner_id, str(folder))  # refused for the same folders as opening any other
    except folders.Refused as error:
        folder.rmdir()  # it was made a moment ago and is empty
        raise Refused(str(error))

    for inner, part in parts_of(stack, stacks):
        (folder / inner).mkdir(exist_ok=True)

        for file, text in part.get("files", {}).items():
            (folder / inner / file).write_text(text, encoding="utf-8", newline="\n")

    if git and shutil.which("git"):
        subprocess.run(["git", "init", "--quiet"], cwd=folder, capture_output=True, timeout=30)

    keep(session, owner_id, home=str(parent.resolve()))
    command = command_for(stack, stacks)

    try:
        terminal = terminals.start(project, run=command, name=f"Setting up {stack['name']}") if command else None
    except terminals.Refused as error:
        raise Refused(f"The project was made, but its set-up could not be started: {error}")

    return project, terminal
