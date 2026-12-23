"""Trusted folders. An agent normally works in a workspace of its own that the app made for it. The owner can instead
trust a real folder on this computer, such as a project, and the agent then works there directly: it can read, change
and delete what is inside, and run commands there. It can reach nothing outside the folder and can never delete the
folder itself. Everything the app keeps about that work, such as snapshots and builders' copies, stays in the app's own
storage and never goes into the folder.

One folder per agent is the default. The number is an owner setting, not a rule in code. An agent works in one folder
at a time: the one in use."""
import hashlib
import os
import string
from pathlib import Path

from sqlalchemy import select

from app.persistence.models import Setting, TrustedFolder, now
from app.runtime.snapshots import Snapshots
from app.tools import file_tools
from app.tools.workspace_tools import agent_workspace

SETTING = "folders"
DEFAULTS = {"max_folders": 1}  # how many folders one agent may be trusted with
MAX_LISTED = 500
APP = file_tools.WORKSPACE.parent  # the running app's own backend folder
SYSTEM = [
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/root", "/sbin", "/sys", "/usr", "/var",
    "/System", "/Library", "/Applications", "/private",
    "C:/Windows", "C:/Program Files", "C:/Program Files (x86)", "C:/ProgramData",
]


class Refused(ValueError):
    """Why a folder cannot be trusted, in words for the person who asked."""


def load(session, owner_id):
    owned = Setting.owner_id.is_(None) if owner_id is None else Setting.owner_id == owner_id
    saved = session.scalar(select(Setting).where(owned, Setting.name == SETTING))

    return {**DEFAULTS, **{key: value for key, value in (saved.value if saved else {}).items() if key in DEFAULTS}}


def save(session, owner_id, values):
    owned = Setting.owner_id.is_(None) if owner_id is None else Setting.owner_id == owner_id
    saved = session.scalar(select(Setting).where(owned, Setting.name == SETTING))

    if saved is None:
        saved = Setting(owner_id=owner_id, name=SETTING, value={})
        session.add(saved)

    saved.value = {key: values[key] for key in DEFAULTS if key in values}
    saved.updated_at = now()
    session.commit()

    return load(session, owner_id)


def within(inner, outer):
    return inner == outer or inner.is_relative_to(outer)


def check(path):
    """The real folder a path names, or Refused. A link is followed first, so what is trusted is always where the files
    really are, and a folder is refused when trusting it would hand over far more than a project."""
    text = (path or "").strip()

    if not text or not Path(text).expanduser().is_absolute():
        raise Refused("Give the full path of the folder.")

    try:
        folder = Path(text).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        raise Refused("That folder does not exist on this computer.")

    if not folder.is_dir():
        raise Refused("That is a file, not a folder.")

    home = Path.home().resolve()

    if folder == Path(folder.anchor):
        raise Refused("A whole drive is too much to trust. Choose the folder of one project.")

    if within(home, folder):
        raise Refused("Your home folder is too much to trust. Choose the folder of one project inside it.")

    if any(within(folder, Path(place)) for place in SYSTEM if Path(place).is_absolute()):
        raise Refused("That is a system folder. Choose the folder of one project.")

    if within(APP.resolve(), folder) or within(folder, APP.resolve()):
        raise Refused(
            "That folder holds this app while it is running, with its keys and its database. "
            "Make a second copy of the project and trust that, so an agent can work on it without stopping the app."
        )

    return folder


def roots():
    """Where browsing for a folder can start: the home folder, and each drive on Windows."""
    places = [Path.home()]

    if os.name == "nt":
        places += [Path(f"{letter}:/") for letter in string.ascii_uppercase if Path(f"{letter}:/").exists()]
    else:
        places.append(Path("/"))

    return [{"name": str(place), "path": str(place)} for place in places]


def browse(path):
    """The folders inside a folder, so one can be picked. Only names are shown, never what is in a file."""
    folder = Path(path).expanduser().resolve() if (path or "").strip() else Path.home().resolve()

    if not folder.is_dir():
        raise Refused("That folder does not exist on this computer.")

    inside = []

    try:
        for item in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            try:
                if item.is_dir() and not item.name.startswith((".", "$")):
                    inside.append({"name": item.name, "path": str(item)})
            except OSError:
                continue  # a folder this account may not look at

            if len(inside) >= MAX_LISTED:
                break
    except OSError:
        raise Refused("That folder cannot be opened.")

    return {
        "path": str(folder), "name": folder.name or str(folder), "parent": None if folder.parent == folder else str(folder.parent),
        "folders": inside, "roots": roots(),
    }


def of(session, agent_id):
    return list(session.scalars(select(TrustedFolder).where(TrustedFolder.agent_id == agent_id).order_by(TrustedFolder.created_at, TrustedFolder.id)))


def shown(folder):
    return {
        "id": str(folder.id), "path": folder.path, "name": Path(folder.path).name, "in_use": folder.in_use, "missing": not Path(folder.path).is_dir(),
        "project_id": str(folder.project_id) if folder.project_id else None,
    }


def listing(session, agent):
    return {"folders": [shown(folder) for folder in of(session, agent.id)], "max_folders": load(session, agent.owner_id)["max_folders"]}


def trust(session, agent, path):
    """Trusts a folder for an agent and puts it in use."""
    folder = check(path)
    held = of(session, agent.id)
    limit = load(session, agent.owner_id)["max_folders"]

    if any(Path(other.path) == folder for other in held):
        raise Refused("That folder is already trusted for this agent.")

    if len([other for other in held if other.project_id is None]) >= limit:  # a project the agent was let into is the owner's own choice each time, and is not counted
        raise Refused(f"This agent already has {limit} trusted folder{'s' if limit != 1 else ''}, which is the most allowed. Remove one first, or raise the number in the settings.")

    for other in held:
        other.in_use = False

    added = TrustedFolder(agent_id=agent.id, path=str(folder), in_use=True)
    session.add(added)
    session.commit()

    return added


def use(session, agent, folder_id):
    """Puts one of an agent's trusted folders in use, or none of them (folder_id None), which sends the agent back to its own workspace."""
    held = of(session, agent.id)

    if folder_id is not None and not any(folder.id == folder_id for folder in held):
        raise LookupError("Folder not found")

    for folder in held:
        folder.in_use = folder.id == folder_id

    session.commit()


def forget(session, agent, folder_id):
    """Stops trusting a folder. Only the trust goes: the folder and everything in it are left exactly as they are."""
    folder = next((folder for folder in of(session, agent.id) if folder.id == folder_id), None)

    if folder is None:
        raise LookupError("Folder not found")

    session.delete(folder)
    session.commit()


def trusted_path(session, agent_id, path):
    """True when a path is one of the folders this agent is trusted with right now."""
    return path is not None and any(folder.path == str(path) for folder in of(session, agent_id))


def working_folder(session, agent_id):
    """Where an agent works: the trusted folder in use, or its own workspace when there is none or the folder has gone."""
    chosen = next((folder for folder in of(session, agent_id) if folder.in_use), None)

    if chosen is not None and Path(chosen.path).is_dir():
        return Path(chosen.path)

    return agent_workspace(agent_id)


def own(agent_id, workspace):
    return Path(workspace) == agent_workspace(agent_id)


def key(workspace):
    workspace = Path(workspace)
    name = "".join(letter if letter.isalnum() or letter in "-_" else "-" for letter in workspace.name)[:40]

    return f"{name}-{hashlib.sha256(str(workspace).encode('utf-8')).hexdigest()[:12]}"


def snapshot_store(agent_id, workspace):
    """Where the snapshots of a workspace are kept. For a trusted folder that is the app's own storage, never beside the folder."""
    return None if own(agent_id, workspace) else agent_workspace(agent_id).parent / ".snapshots" / key(workspace)


def copies(agent_id, workspace):
    """Where builders' copies of a workspace are made. For a trusted folder that is the app's own storage as well."""
    return None if own(agent_id, workspace) else agent_workspace(agent_id).parent / ".team"


def snapshots_for(agent_id, workspace, run_id):
    return Snapshots(workspace, run_id, store=snapshot_store(agent_id, workspace))


def run_folder(session, record):
    """The folder a saved run worked in. A run that worked in a trusted folder carries on there only while it is still trusted."""
    if record.folder is None:
        return agent_workspace(record.agent_id)

    if not trusted_path(session, record.agent_id, record.folder) or not Path(record.folder).is_dir():
        raise Refused("That run worked in a folder that is no longer trusted, so it cannot carry on. Trust the folder again to resume it.")

    return Path(record.folder)
