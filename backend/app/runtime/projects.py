"""Projects. A project is a folder the owner has opened to work in. It belongs to the owner, so it is there before any
agent is, and any number of the owner's agents can be let into it. An agent that is let in works there through the same
trusted-folder rules as before (see folders.py): it reaches nothing outside the folder and can never delete the folder.

A project also holds the owner's locks: the files and folders in it that no agent may change (see locks.py)."""
from pathlib import Path

from sqlalchemy import select

from app.persistence.models import Project, TrustedFolder, now
from app.runtime import folders, locks
from app.runtime.folders import Refused

NAME_CHARS = 80
MOST_LOCKS = 500
MOST_LISTED = 1000  # the most entries shown for one folder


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


def find(session, project_id, owner_id):
    """A project by its id, for its owner. With sign-in switched off there is no owner and any project is found."""
    project = session.get(Project, project_id)

    if project is None or (owner_id is not None and project.owner_id != owner_id):
        raise LookupError("Project not found")

    return project
