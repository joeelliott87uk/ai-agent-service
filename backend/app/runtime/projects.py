"""Projects. A project is a folder the owner has opened to work in. It belongs to the owner, so it is there before any
agent is, and any number of the owner's agents can be let into it. An agent that is let in works there through the same
trusted-folder rules as before (see folders.py): it reaches nothing outside the folder and can never delete the folder.

A project also holds the owner's locks: the files and folders in it that no agent may change (see locks.py)."""
import json
import os
import shutil
import time
import uuid
from pathlib import Path

from sqlalchemy import select

from app.persistence.models import Project, TrustedFolder, now
from app.runtime import folders, locks
from app.runtime.folders import Refused
from app.tools import file_tools

NAME_CHARS = 80
MOST_LOCKS = 500
MOST_LISTED = 1000  # the most entries shown for one folder
MOST_EDITED_BYTES = 5_000_000  # a bigger file is not opened in the editor
MOST_FOUND = 50  # the most files a search by name gives back
MOST_SEARCHED = 50_000  # the most files a search by name looks at, so a huge folder cannot hold the page up
BOM = b"\xef\xbb\xbf"
NOT_SEARCHED = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", ".cache", ".pytest_cache"}  # folders of other people's files or built ones


BIN_DAYS = 7  # how long something the owner deleted can still be put back


class Changed(Exception):
    """A file was changed on disk after it was opened, so saving over it would lose that change."""


def of(session, owner_id):
    """The owner's projects, the one opened last first. With sign-in switched off there is no owner and every project is shown."""
    query = select(Project) if owner_id is None else select(Project).where(Project.owner_id == owner_id)

    return list(session.scalars(query.order_by(Project.opened_at.desc(), Project.created_at.desc())))


def members(session, project):
    return list(session.scalars(select(TrustedFolder).where(TrustedFolder.project_id == project.id).order_by(TrustedFolder.created_at, TrustedFolder.id)))


def shown(session, project):
    folder = Path(project.path)

    return {
        "id": str(project.id), "name": project.name, "path": project.path, "missing": not folder.is_dir(),
        "locked": [{"path": path, "missing": not (folder / path).exists()} for path in project.locked or []],
        "agents": [{"id": str(row.agent_id), "in_use": row.in_use} for row in members(session, project)],
        "opened_at": project.opened_at.isoformat(),
    }


def listing(session, owner_id):
    return [shown(session, project) for project in of(session, owner_id)]


def open_folder(session, owner_id, path, name=None):
    """Opens a folder as a project, or opens again the project that folder already is. The same folders are refused as
    for trusting one: a whole drive, the home folder, a system folder and the folder this app runs from."""
    folder = folders.check(path)
    project = next((project for project in of(session, owner_id) if Path(project.path) == folder), None)

    if project is None:
        project = Project(owner_id=owner_id, name=named(name, folder), path=str(folder), locked=[])
        session.add(project)
    elif (name or "").strip():
        project.name = named(name, folder)

    project.opened_at = now()
    session.commit()
    locks.put(project.path, project.locked or [])

    return project


def named(name, folder):
    return ((name or "").strip() or folder.name)[:NAME_CHARS]


def rename(session, project, name):
    if not (name or "").strip():
        raise Refused("Give the project a name.")

    project.name = named(name, Path(project.path))
    session.commit()

    return project


def close(session, project):
    """Closes a project. The agents that were let in lose their way in and the locks go with it. The folder is untouched."""
    for row in members(session, project):
        session.delete(row)

    locks.drop(project.path)
    session.delete(project)
    session.commit()


def let_in(session, project, agent):
    """Lets one of the owner's agents work in the project and puts the project in use for it. The agent's other folders
    stay trusted and are only put aside."""
    if None not in (agent.owner_id, project.owner_id) and agent.owner_id != project.owner_id:
        raise LookupError("Agent not found")  # never somebody else's agent, whatever the route above checked

    if not Path(project.path).is_dir():
        raise Refused("That project's folder is no longer on this computer.")

    held = folders.of(session, agent.id)
    row = next((row for row in held if Path(row.path) == Path(project.path)), None)

    if row is None:
        row = TrustedFolder(agent_id=agent.id, path=project.path, project_id=project.id)
        session.add(row)

    row.project_id = project.id

    for other in held:
        other.in_use = False

    row.in_use = True
    session.commit()

    return row


def take_out(session, project, agent):
    """Ends an agent's way into the project. It goes back to its own workspace, or to another folder when one is put in use."""
    row = next((row for row in members(session, project) if row.agent_id == agent.id), None)

    if row is None:
        raise LookupError("That agent is not in this project.")

    session.delete(row)
    session.commit()


def lock(session, project, paths):
    """Sets what is locked in a project: the whole list, replacing the one before. Each path must be inside the folder and
    must be there now, so a slip of the keyboard is caught instead of locking nothing. Returns the locks as they are kept."""
    folder = Path(project.path).resolve()

    if len(paths) > MOST_LOCKS:
        raise Refused(f"That is more than {MOST_LOCKS} locks. Lock a folder instead of each file in it.")

    wanted = []

    for path in paths:
        try:
            relative = locks.clean(path)
        except ValueError as error:
            raise Refused(str(error))

        real = (folder / relative).resolve()

        if real == folder or not real.is_relative_to(folder):
            raise Refused(f"{path} is not inside the project.")

        kept = locks.relative(folder, real)

        if not real.exists() and not any(locks.under(kept, old) for old in project.locked or []):
            raise Refused(f"{path} is not in the project. Check the name, or make it first and then lock it.")

        wanted.append(kept)

    project.locked = list(locks.tidy(wanted)) if wanted else []
    session.commit()
    locks.put(project.path, project.locked)

    return project.locked


def entries(project, path=""):
    """What is in one folder of a project, folders first, so files can be picked to lock. Names and sizes only, never
    what is in a file. Each entry says which lock covers it, if one does."""
    root = Path(project.path).resolve()
    folder = (root / (path or "")).resolve()

    if folder != root and not folder.is_relative_to(root):
        raise Refused("That is not inside the project.")

    if not folder.is_dir():
        raise Refused("That folder is not in the project.")

    found = []

    try:
        items = sorted(folder.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
    except OSError:
        raise Refused("That folder cannot be opened.")

    for item in items[:MOST_LISTED]:
        try:
            real = item.resolve()
            kind = "folder" if item.is_dir() else "file"
            size = None if kind == "folder" else item.stat().st_size
        except OSError:
            continue  # something this account may not look at

        if not real.is_relative_to(root):
            continue  # a link that leads out of the project is not part of it

        relative = item.relative_to(root).as_posix()
        found.append({"name": item.name, "path": relative, "kind": kind, "size": size, "locked_by": locks.covering(root, item)})

    here = folder.relative_to(root).as_posix()

    return {"path": "" if here == "." else here, "entries": found, "more": len(items) > MOST_LISTED}


def place(project, path):
    """The real place a path in a project names. Links are followed first, so nothing reaches outside the folder."""
    root = Path(project.path).resolve()
    text = str(path or "").strip()

    if not text:
        raise Refused("Give the path of a file in the project.")

    target = (root / text).resolve()

    if target == root or not target.is_relative_to(root):
        raise Refused("That is not inside the project.")

    return root, target


def version_of(target):
    """What a file looked like when it was read: when it last changed and how big it was. A save hands this back, and is
    refused when the file has changed since."""
    seen = target.stat()

    return f"{seen.st_mtime_ns}-{seen.st_size}"


def read_file(project, path):
    """A text file of the project, for the owner's editor. Its line endings come back exactly as they are on disk."""
    root, target = place(project, path)

    if not target.is_file():
        raise Refused(f"{path} is not a file in the project.")

    size = target.stat().st_size

    if size > MOST_EDITED_BYTES:
        raise Refused(f"{target.name} is {size / 1_000_000:.1f} MB, which is too large to open in the editor.")

    version = version_of(target)
    data = target.read_bytes()
    marked = data.startswith(BOM)

    try:
        if b"\0" in data[:8192]:
            raise UnicodeDecodeError("utf-8", b"", 0, 1, "binary")

        content = data[len(BOM) if marked else 0:].decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(f"{target.name} is not a text file, so it cannot be opened in the editor.")

    return {
        "path": target.relative_to(root).as_posix(), "name": target.name, "content": content, "version": version, "bom": marked,
        "locked_by": locks.covering(root, target),
    }


def write_file(project, path, content, version=None, bom=False, create=False):
    """Saves a file from the owner's editor, byte for byte as it was sent. The owner may change anything in their own
    project, locked or not: a lock is for agents. An existing file is only saved over when it is still as it was when
    it was opened (version), unless no version is given, which means "save mine over whatever is there"."""
    root, target = place(project, path)
    data = (BOM if bom else b"") + content.encode("utf-8")

    if len(data) > MOST_EDITED_BYTES:
        raise Refused("That is too large to save from the editor.")

    if create:
        if target.exists():
            raise Refused(f"{path} is already in the project.")

        plain(path)

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise Refused("That folder cannot be made.")
    elif not target.is_file():
        raise Refused(f"{path} is no longer a file in the project.")
    elif version is not None and version_of(target) != version:
        raise Changed(f"{target.name} was changed on disk after you opened it.")

    try:
        target.write_bytes(data)
    except OSError as error:
        raise Refused(f"{target.name} could not be saved: {error.strerror or error}.")

    return {"path": target.relative_to(root).as_posix(), "name": target.name, "version": version_of(target), "locked_by": locks.covering(root, target)}


def plain(path):
    """Refuses a path for something new whose parts are empty, dots, or have a space at either end."""
    if any(part in ("", ".", "..") or part != part.strip() for part in str(path).replace("\\", "/").strip("/").split("/")):
        raise Refused("Give a plain path, such as src/notes.md.")


def spot(project, path):
    """Where a path in a project is, as it was written, once it is known to lead nowhere outside the folder. Unlike
    place it does not follow a link at the end, so moving or deleting a link acts on the link and not on what it points at."""
    root, real = place(project, path)
    parts = [part for part in str(path).replace("\\", "/").strip().strip("/").split("/") if part not in ("", ".")]

    if ".." in parts:
        return root, real  # nothing to tell apart: the resolved place is the only safe reading

    here = root.joinpath(*parts)

    if not here.parent.resolve().is_relative_to(root):
        raise Refused("That is not inside the project.")

    return root, here


def make_folder(project, path):
    root, target = spot(project, path)
    plain(path)

    if target.exists():
        raise Refused(f"{path} is already in the project.")

    try:
        target.mkdir(parents=True)
    except OSError:
        raise Refused("That folder cannot be made.")

    return {"path": target.relative_to(root).as_posix(), "name": target.name}


def move(session, project, source, target):
    """Renames or moves a file or folder inside the project. Nothing is ever moved onto something that is already
    there. A lock on what is moved, or on anything inside it, moves with it, so it is still locked where it lands."""
    root, was = spot(project, source)
    _, will = spot(project, target)
    plain(target)

    if not was.exists() and not was.is_symlink():
        raise Refused(f"{source} is not in the project.")

    same = will.exists() and os.path.samefile(was, will)  # the same thing under a name that differs only in capitals

    if will.exists() and not same:
        raise Refused(f"{target} is already in the project.")

    if was.is_dir() and not was.is_symlink() and will.resolve().is_relative_to(was.resolve()) and not same:
        raise Refused("A folder cannot be moved into itself.")

    old, new = was.relative_to(root).as_posix(), will.relative_to(root).as_posix()

    try:
        will.parent.mkdir(parents=True, exist_ok=True)
        os.rename(was, will)
    except OSError as error:
        raise Refused(f"That could not be moved: {error.strerror or error}.")

    held = project.locked or []
    moved = [new + lock[len(old):] if locks.under(lock, old) else lock for lock in held]

    if moved != held:
        project.locked = list(locks.tidy(moved))
        session.commit()
        locks.put(project.path, project.locked)

    return {"from": old, "to": new, "kind": "folder" if will.is_dir() else "file"}


def bin_of(project):
    """Where what the owner deletes from a project is kept until it is put back or its time is up. It is in the app's own
    storage, never in the project, so nothing of ours is left among the owner's files."""
    return file_tools.WORKSPACE / "agents" / ".deleted" / folders.key(project.path)  # beside the snapshots, which are kept the same way


def empty_old(project, now=None):
    """Removes for good what was deleted more than BIN_DAYS ago."""
    home = bin_of(project)

    if not home.is_dir():
        return

    for item in home.iterdir():
        try:
            if (now or time.time()) - item.stat().st_mtime > BIN_DAYS * 86400:
                shutil.rmtree(item, ignore_errors=True)
        except OSError:
            continue


def delete(project, path):
    """Deletes a file or folder for the owner, in a way that can be undone: it is moved out of the project and kept for
    BIN_DAYS. Returns the id to put it back with."""
    root, target = spot(project, path)

    if not target.exists() and not target.is_symlink():
        raise Refused(f"{path} is not in the project.")

    empty_old(project)
    kept = uuid.uuid4().hex
    home = bin_of(project) / kept
    relative = target.relative_to(root).as_posix()

    try:
        home.mkdir(parents=True)
        (home / "where.json").write_text(json.dumps({"path": relative}), encoding="utf-8")
        shutil.move(str(target), str(home / "it"))
    except OSError as error:
        shutil.rmtree(home, ignore_errors=True)
        raise Refused(f"That could not be deleted: {error.strerror or error}.")

    return {"id": kept, "path": relative}


def restore(project, kept):
    """Puts back something that was deleted, where it was. Never over something that has since been put there."""
    if not (isinstance(kept, str) and len(kept) == 32 and all(letter in "0123456789abcdef" for letter in kept)):
        raise Refused("That cannot be put back.")

    home = bin_of(project) / kept

    try:
        relative = json.loads((home / "where.json").read_text(encoding="utf-8"))["path"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("That can no longer be put back.")

    root, target = spot(project, relative)

    if target.exists() or target.is_symlink():
        raise Refused(f"{relative} is in the project again, so the deleted one was not put back over it.")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(home / "it"), str(target))
    except OSError as error:
        raise Refused(f"That could not be put back: {error.strerror or error}.")

    shutil.rmtree(home, ignore_errors=True)

    return {"path": relative, "kind": "folder" if target.is_dir() else "file"}


def score(query, path):
    """How well a file's path matches what was typed, lower being better, or None when it does not match at all. A match
    in the file's own name beats one in its folders, and letters typed in order with gaps still match."""
    name = path.rsplit("/", 1)[-1]

    if query in name:
        return (0, name.index(query), len(path))

    if query in path:
        return (1, path.index(query), len(path))

    at = 0

    for letter in query:
        at = path.find(letter, at) + 1

        if at == 0:
            return None

    return (2, at, len(path))


def find_files(project, query):
    """The files whose path matches what was typed, best first, for opening one quickly by name. With nothing typed it
    gives the files nearest the top of the project."""
    root = Path(project.path).resolve()
    wanted = "".join(str(query or "").lower().replace("\\", "/").split())
    found, looked = [], 0

    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name not in NOT_SEARCHED)

        for name in sorted(names):
            looked += 1
            path = (Path(folder) / name).relative_to(root).as_posix()
            rank = score(wanted, path.lower()) if wanted else (path.count("/"), 0, len(path))

            if rank is not None:
                found.append((rank, path))

        if looked >= MOST_SEARCHED:
            break

    found.sort()

    return {"files": [path for _, path in found[:MOST_FOUND]], "more": len(found) > MOST_FOUND or looked >= MOST_SEARCHED}


def find(session, project_id, owner_id):
    """A project by its id, for its owner. With sign-in switched off there is no owner and any project is found."""
    project = session.get(Project, project_id)

    if project is None or (owner_id is not None and project.owner_id != owner_id):
        raise LookupError("Project not found")

    return project
