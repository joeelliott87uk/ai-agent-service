"""What a job changed in a project, for the owner to review.

A job is one run of an agent in the project's folder. The snapshots it took before each step already hold the files as
they were before its first change, and one more is taken when it stops, so a job has a start and an end. Everything here
is read from those: which files the job touched, what each held before, and what is on disk now. Nothing is copied.

The owner can accept a file, which only writes down that they have seen it as it is now, or put it back as it was before
the job. Putting back saves the present first, the same as any revert, so it can itself be undone. A file the owner has
locked is never put back, the same as it is never changed.
"""

import logging

from sqlalchemy import select

from app.persistence.models import Agent, RunRecord, now
from app.runtime import folders, locks
from app.runtime.snapshots import END_OF_JOB

LOG = logging.getLogger("uvicorn.error")

MOST_JOBS = 10  # the newest jobs listed for a project
MOST_SHOWN_BYTES = 1_000_000  # a bigger file is listed, and not shown side by side
WORKING = "running"
WORKED_OUT = {}  # what each job's files were found to be, and what that rested on. The page asks every few seconds, and nearly always nothing has moved


class Refused(ValueError):
    pass


def snapshots_of(project, record):
    return folders.snapshots_for(record.agent_id, project.path, record.id)


def of(session, project):
    """The newest jobs agents have done in this project."""
    return session.scalars(
        select(RunRecord)
        .where(RunRecord.folder == project.path, RunRecord.status != "discarded")
        .order_by(RunRecord.created_at.desc())
        .limit(MOST_JOBS)
    ).all()


def find(session, project, run_id):
    record = session.get(RunRecord, run_id)

    if record is None or record.folder != project.path or record.status == "discarded":
        raise LookupError("Job not found")

    return record


def span(snapshots, record, present):
    """Where a job starts and ends, as two saved states. It starts before its first change. It ends where it stopped
    working, or at the present while it is still working. A job from before endings were saved ends where the next
    job in the folder began, or at the present when there is none. None when the job changed nothing."""
    own = snapshots.numbers()

    if not own:
        return None

    first, last = own[0], own[-1]
    ends = [item for item in own if item["label"] == END_OF_JOB]

    if record.status == WORKING:
        return first, present

    if ends:
        return first, ends[-1]["tree"]  # the last time it stopped. What was saved after that is the owner putting files back

    later = [item for item in snapshots.numbers(every_run=True) if item["number"] > last["number"]]

    return first, later[0]["tree"] if later else present


def files(snapshots, record, present=None):
    """Every file a job touched, with how it stands now against how it was before the job."""
    try:
        if not snapshots.available():
            return []

        present = present or snapshots.tree()
        rests_on = (present, record.status, record.updated_at, repr(record.reviewed), locks.of(snapshots.workspace))
        known = WORKED_OUT.get(record.id)

        if known and known[0] == rests_on:
            return [dict(item) for item in known[1]]

        found = present and span(snapshots, record, present)
        first, end = found or (None, None)
        touched = snapshots.between(first["commit"], end) if found else {}
        standing = snapshots.between(first["commit"], present) if touched else {}
        counts = snapshots.line_counts(first["commit"], present) if touched else {}
        since = snapshots.between(end, present) if touched and end != present else {}
        seen = record.reviewed or {}
        listed = []

        for path, (before, _) in sorted(touched.items()):
            after = standing[path][1] if path in standing else before
            added, removed = counts.get(path, (0, 0))
            state = "put back" if after == before else "added" if before is None else "deleted" if after is None else "changed"

            listed.append({
                "path": path, "state": state, "added": added, "removed": removed, "text": added is not None,
                "accepted": state != "put back" and seen.get(path) == (after or ""),
                "changed_since": path in since and state != "put back",  # the owner or a later job has changed it again after this job stopped
                "locked_by": locks.covering(snapshots.workspace, path),
            })

        if len(WORKED_OUT) > 200:
            WORKED_OUT.clear()

        WORKED_OUT[record.id] = (rests_on, [dict(item) for item in listed])

        return listed
    except Exception:
        LOG.exception("Could not list what a job changed")
        return []


def waiting(listed):
    """How many of a job's files the owner has neither accepted nor put back."""
    return sum(1 for item in listed if item["state"] != "put back" and not item["accepted"])


def shown(session, project, record, present=None):
    listed = files(snapshots_of(project, record), record, present)
    agent = session.get(Agent, record.agent_id)

    return {
        "id": str(record.id), "agent_id": str(record.agent_id), "agent": agent.name if agent else "An agent that has gone",
        "goal": record.goal, "status": record.status, "working": record.status == WORKING,
        "started_at": record.created_at.isoformat(), "files": listed, "waiting": waiting(listed),
    }


def listing(session, project):
    """The project's jobs that changed something, newest first, each with its files, and any job still working. The
    folder is read once and shared by all of them."""
    records = of(session, project)

    if not records:
        return []

    present = snapshots_of(project, records[0]).tree()
    jobs = [shown(session, project, record, present) for record in records]

    return [job for job in jobs if job["files"] or job["working"]]  # a chat that changed nothing is not a job to review


def readable(snapshots, name):
    """The text a saved file holds. None for no file, and a word in place of text that cannot be shown."""
    if name is None:
        return None, None

    if snapshots.size(name) > MOST_SHOWN_BYTES:
        return None, "too large"

    data = snapshots.contents(name)

    try:
        if b"\0" in data[:8192]:
            raise UnicodeDecodeError("utf-8", b"", 0, 1, "binary")

        return data.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        return None, "not text"


def file(project, record, path):
    """One file a job touched: its text before the job and its text now, for showing side by side."""
    snapshots = snapshots_of(project, record)
    present = snapshots.tree() if snapshots.available() else None
    found = present and span(snapshots, record, present)

    if not found:
        raise Refused("That job changed nothing.")

    first, end = found
    touched = snapshots.between(first["commit"], end)

    if path not in touched:
        raise Refused(f"That job did not change {path}.")

    before = touched[path][0]
    after = snapshots.between(first["commit"], present).get(path, (before, before))[1]
    old, old_problem = readable(snapshots, before)
    new, new_problem = readable(snapshots, after)

    return {"path": path, "before": old, "after": new, "cannot_show": old_problem or new_problem}


def touched_by(snapshots, record):
    present = snapshots.tree() if snapshots.available() else None
    found = present and span(snapshots, record, present)

    if not found:
        raise Refused("That job changed nothing.")

    first, end = found

    return first, present, snapshots.between(first["commit"], end)


def accept(session, project, record, paths):
    """Writes down that the owner has seen these files as they are now. A file changed again afterwards is waiting again."""
    snapshots = snapshots_of(project, record)
    first, present, touched = touched_by(snapshots, record)
    standing = snapshots.between(first["commit"], present)
    seen = dict(record.reviewed or {})

    for path in paths:
        if path not in touched:
            raise Refused(f"That job did not change {path}.")

        seen[path] = standing[path][1] or "" if path in standing else touched[path][0] or ""

    record.reviewed = seen
    record.updated_at = now()
    session.commit()


def put_back(session, project, record, paths=None):
    """Puts files back as they were before the job: the ones named, or every file the job touched. The present is saved
    first, so this can be undone, and what the owner has locked is left as it is. A whole job is only undone once it has
    stopped working, because an agent that is still writing would only write the files again."""
    snapshots = snapshots_of(project, record)
    first, _, touched = touched_by(snapshots, record)

    if paths is None:
        if record.status == WORKING:
            raise Refused("That job is still working. Stop it first, then undo it.")

        paths = list(touched)

    for path in paths:
        if path not in touched:
            raise Refused(f"That job did not change {path}.")

    done = snapshots.revert(first["number"], only=set(paths))
    seen = {path: name for path, name in (record.reviewed or {}).items() if path not in paths}
    record.reviewed = seen
    record.updated_at = now()
    session.commit()

    return {"restored": done["restored"], "removed": done["removed"], "locked": done.get("locked", 0), "checkpoint": done["safety"]}
