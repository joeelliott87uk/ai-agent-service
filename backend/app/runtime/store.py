"""Packages kept once for the whole computer, so a new project does not download and install what the last one already
did.

Each kind of package has an installer that keeps one store on the computer and links what a project needs out of it:
uv for Python, pnpm for Node. A project still gets its own .venv or node_modules, so nothing about how it runs changes
and one project cannot break another. What changes is that making them takes seconds and works without a connection
once a package has been fetched once.

A kind is a row in the table below. When its installer is not on the computer, the plain one is used instead (pip, npm),
so nothing here can stop a project from being made."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

from app.runtime import terminals

INSTALL_SECONDS = 300

# A name as its installer takes it, and nothing a command line would read as anything else
PYTHON_PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?\s*((==|>=|<=|~=|!=|<|>)\s*[A-Za-z0-9.*+!_-]+)?")
NODE_PACKAGE = re.compile(r"(@[a-z0-9._-]+/)?[a-z0-9._-]+(@[A-Za-z0-9._-]+)?")

KINDS = {
    "python": {"title": "Python", "installer": "uv", "plain": "pip", "package": PYTHON_PACKAGE, "get": [sys.executable, "-m", "pip", "install", "--quiet", "uv"]},
    "node": {"title": "Node", "installer": "pnpm", "plain": "npm", "package": NODE_PACKAGE, "get": ["npm", "install", "--global", "pnpm"]},
}
MOST_EXTRA = 60


class Refused(Exception):
    """It could not be done, with a reason the page can show."""


def beside_this_python(program):
    """A program installed into the Python this app runs on, which is not on the PATH a terminal has."""
    for name in ((f"{program}.exe",) if terminals.WINDOWS else (program,)):
        found = Path(sys.executable).parent / name

        if found.is_file():
            return str(found)

    return None


def installer(kind):
    """The program that keeps this kind's store, as a terminal can run it, or None when it is not on this computer."""
    program = KINDS[kind]["installer"]
    found = shutil.which(program) or (beside_this_python(program) if kind == "python" else None)

    if not found:
        return None

    on_path = shutil.which(program) is not None

    return program if on_path else (f'"{found}"' if " " in found else found)


def status():
    """Each kind of package, and whether it is kept once for the whole computer here."""
    return [{"kind": kind, "title": row["title"], "installer": row["installer"], "plain": row["plain"], "shared": installer(kind) is not None} for kind, row in KINDS.items()]


def get(kind):
    """Puts a kind's installer on the computer. It is one small program, so this is done here and waited for."""
    row = KINDS.get(kind)

    if row is None:
        raise Refused("There is no such kind of package.")

    if installer(kind):
        return

    program = shutil.which(row["get"][0]) or row["get"][0]

    try:
        done = subprocess.run([program, *row["get"][1:]], capture_output=True, text=True, timeout=INSTALL_SECONDS, stdin=subprocess.DEVNULL, shell=False)
    except FileNotFoundError:
        raise Refused(f"{row['get'][0]} is needed to install {row['installer']}, and it is not on this computer.")
    except subprocess.TimeoutExpired:
        raise Refused(f"Installing {row['installer']} took too long and was stopped. Try again when the connection is better.")

    if done.returncode != 0 or not installer(kind):
        said = (done.stderr or done.stdout or "").strip().splitlines()

        raise Refused(f"{row['installer']} could not be installed{': ' + said[-1][:300] if said else '.'}")


def named(kind, packages):
    """The owner's packages for a kind, tidied, or Refused with the one that cannot be a package's name."""
    kept = []

    for package in packages:
        package = package.strip()

        if not package:
            continue

        if not KINDS[kind]["package"].fullmatch(package):
            raise Refused(f"{package} cannot be the name of a {KINDS[kind]['title']} package.")

        if package not in kept:
            kept.append(package)

    if len(kept) > MOST_EXTRA:
        raise Refused(f"That is more than {MOST_EXTRA} packages for one stack.")

    return kept


def or_without_a_connection(command):
    """A uv command that, when it cannot reach the package index, is run again from the store alone."""
    return f"({command} || {command} --offline)"


def words():
    """What a stack's commands can say in place of an installer, and what each stands for on this computer. The venv is
    made with pip in it, so anything that calls pip for itself still works."""
    uv, pnpm = installer("python"), installer("node")
    python = "python" if shutil.which("python") else "python3"
    venv = ".venv\\Scripts\\python.exe" if terminals.WINDOWS else ".venv/bin/python"

    return {
        "{python}": python,
        "{venv}": venv,
        "{new_venv}": f"{uv} venv --seed --quiet .venv" if uv else f"{python} -m venv .venv",
        "{install_listed}": or_without_a_connection(f"{uv} pip install -r requirements.txt") if uv else f"{venv} -m pip install -r requirements.txt",
        "{node_install}": f"{pnpm} install --prefer-offline" if pnpm else "npm install",
        "{node_add}": f"{pnpm} add --prefer-offline" if pnpm else "npm install",
        "{next_with}": "--use-pnpm" if pnpm else "--use-npm",
    }


def filled(text):
    for word, meaning in words().items():
        text = text.replace(word, meaning)

    return text


def install_listed_into(python, own):
    """The command that installs a project's requirements.txt into the Python it runs on. own says that Python is the
    project's own: the store's installer only ever writes into one of those, never into the computer's."""
    uv = installer("python")

    return or_without_a_connection(f"{uv} pip install --python {python} -r requirements.txt") if uv and own else f"{python} -m pip install -r requirements.txt"
