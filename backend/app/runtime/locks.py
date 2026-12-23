"""Locked files. The owner of a project can lock any file or folder in it, such as model weights or a frozen dataset.
An agent can read what is locked and can never change, move or delete it, whatever tool it uses:

- the file tools refuse before they write,
- a command in the sandbox sees each locked path mounted read-only, so the kernel refuses it,
- every folder between the project and a locked path is a mount of its own, so it cannot be renamed or moved away with
  the locked path inside it,
- a builder's copy of the project carries the same locks, and work brought back from a copy never touches them,
- putting files back from a checkpoint leaves them alone.

The locks of every open project are held here in memory, by folder, so each of those places can ask without being
handed a database. They are filled from the database when the app starts and whenever the owner changes them. Nothing
about any one project, file type or agent is written into this code: what is locked is only ever what the owner chose."""
import os
from pathlib import Path, PurePosixPath

HELD = {}  # the real path of a folder -> the paths locked in it, relative to it, with forward slashes


class Locked(PermissionError):
    """Why a locked path was not touched, in words for the agent and the person reading its steps."""


def key(workspace):
    return os.path.normcase(str(Path(workspace).resolve()))


def clean(path):
    """A path as a lock stores it: relative, forward slashes, no dots. Raises ValueError when it is not a path inside the folder."""
    text = str(path or "").replace("\\", "/").strip().strip("/")
    parts = [part for part in text.split("/") if part not in ("", ".")]

    if not parts or ".." in parts or ":" in parts[0]:
        raise ValueError("Give a file or folder inside the project.")

    return "/".join(parts)


def tidy(paths):
    """The locks without repeats, and without any that sits inside another: locking a folder already covers what is in it."""
    wanted = sorted({clean(path) for path in paths})

    return tuple(path for path in wanted if not any(under(path, other) and path != other for other in wanted))


def under(path, lock):
    """True when a relative path is the locked path or inside it. Letter case is ignored where the computer ignores it."""
    one, other = PurePosixPath(os.path.normcase(path).replace("\\", "/")), PurePosixPath(os.path.normcase(lock).replace("\\", "/"))

    return one == other or other in one.parents


def put(workspace, paths):
    held = tidy(paths)

    if held:
        HELD[key(workspace)] = held
    else:
        HELD.pop(key(workspace), None)

    return held


def drop(workspace):
    HELD.pop(key(workspace), None)


def of(workspace):
    return HELD.get(key(workspace), ())


def relative(workspace, target):
    """A path as the locks know it, or None when it is not inside the folder. Links are followed first, so a link that
    points at a locked file is locked too. The letters keep the case the file really has, which is what Docker must be given."""
    root = Path(workspace).resolve()
    target = Path(target)
    real = (target if target.is_absolute() else root / target).resolve()

    try:
        return real.relative_to(root).as_posix()  # on Windows this already ignores case, as the computer does
    except ValueError:
        return None


def covering(workspace, target):
    """The lock that covers a path, or None."""
    held = of(workspace)

    if not held:
        return None

    path = relative(workspace, target)

    if path is None:
        return None

    return next((lock for lock in held if under(path, lock)), None)


def holding(workspace, target):
    """The locks that are inside a path, for anything that would replace or remove a whole folder."""
    held = of(workspace)
    path = relative(workspace, target) if held else None

    if path is None:
        return []

    return [lock for lock in held if path == "." or under(lock, path)]


def refusal(lock, path=None):
    named = f"{path} is" if path and path != lock else f"{lock} is"
    inside = f" (it is inside {lock}, which is locked)" if path and path != lock else ""

    return f"{named} locked by the owner{inside}. It can be read but not changed, moved or deleted. Leave it as it is, work around it, and tell the owner if the job cannot be done without changing it."


def check(workspace, target):
    """Raises Locked when a path may not be written, replaced or removed."""
    lock = covering(workspace, target)

    if lock is not None:
        raise Locked(refusal(lock, relative(workspace, target)))

    inside = holding(workspace, target)

    if inside:
        raise Locked(f"That would replace or remove {inside[0]}, which the owner has locked. Leave it as it is.")


def free(workspace):
    """A test for one relative path: true when it is not locked. For work that is brought back from a copy."""
    return lambda path: covering(workspace, path) is None


def field(name, value):
    """One part of a Docker --mount setting. The setting is read as comma-separated values, so a path with a comma or a quote in it is quoted."""
    text = f"{name}={value}"

    return '"' + text.replace('"', '""') + '"' if "," in text or '"' in text else text


def mounts(workspace, target="/workspace"):
    """What Docker is told so a command cannot touch what is locked. Each locked path that exists is mounted over itself
    read-only. Each folder above it, up to the project, is mounted over itself as it is: a mount cannot be renamed or
    removed from inside the container, so the locked path cannot be moved away inside its parent either."""
    root = Path(workspace).resolve()
    above, sealed = [], []

    for lock in of(workspace):
        if not (root / lock).exists():
            continue  # nothing is there to protect. The file tools still refuse to make it

        parts = lock.split("/")

        for depth in range(1, len(parts)):
            folder = "/".join(parts[:depth])

            if folder not in above:
                above.append(folder)

        sealed.append(lock)

    args = []

    for folder in above:
        if folder not in sealed:
            args += ["--mount", ",".join(["type=bind", field("source", root / folder), field("target", f"{target}/{folder}")])]

    for lock in sealed:
        args += ["--mount", ",".join(["type=bind", field("source", root / lock), field("target", f"{target}/{lock}"), "readonly"])]

    return args


def told(workspace):
    """What an agent is told about the locks before it starts, so it plans around them instead of finding out by failing."""
    held = of(workspace)

    if not held:
        return ""

    return (
        "The owner has locked these paths in this folder: " + ", ".join(held) + ". You can read them. You cannot change, move, rename or delete them "
        "or anything inside them, with any tool or command, and nothing you do will be allowed to. Plan your work around them."
    )


def load(session):
    """Fills the locks from the database: every open project's own, by its folder. Called when the app starts."""
    from sqlalchemy import select

    from app.persistence.models import Project

    HELD.clear()

    for project in session.scalars(select(Project)):
        put(project.path, project.locked or [])
