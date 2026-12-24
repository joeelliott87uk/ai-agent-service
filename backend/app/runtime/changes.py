"""What a job changed in a project, for the owner to review.

A job is one run of an agent in the project's folder. The snapshots it took before each step already hold the files as
they were before its first change, and one more is taken when it stops, so a job has a start and an end. Everything here
is read from those: which files the job touched, what each held before, and what is on disk now. Nothing is copied.

The owner can accept a file, which only writes down that they have seen it as it is now, or put it back as it was before
the job. Putting back saves the present first, the same as any revert, so it can itself be undone. A file the owner has
locked is never put back, the same as it is never changed.
"""

import logging
import uuid

from sqlalchemy import select

from app.persistence.models import Agent, RunMessage, RunRecord, ToolSession, now
from app.runtime import folders, locks
from app.runtime.runs import detail_for, outcome_for
from app.runtime.snapshots import END_OF_JOB

LOG = logging.getLogger("uvicorn.error")

MOST_JOBS = 10  # the newest jobs listed for a project
MOST_SHOWN_BYTES = 1_000_000  # a bigger file is listed, and not shown side by side
WORKING = "running"
WORKED_OUT = {}  # what each job's files were found to be, and what that rested on. The page asks every few seconds, and nearly always nothing has moved


class Refused(ValueError):
    pass


OUTSIDE = uuid.uuid5(uuid.NAMESPACE_URL, "outside-coding-tools")  # stands where an agent's id would for a job an outside tool did


def outside(record):
    """Whether a job was done by an outside coding tool, such as Claude Code, and not by one of this app's agents."""
    return isinstance(record, ToolSession)


def snapshots_of(project, record):
    return folders.snapshots_for(OUTSIDE if outside(record) else record.agent_id, project.path, record.id)


def doer(session, record, gone="An agent that has gone"):
    """The name of whoever did a job."""
    if outside(record):
        return record.title

    agent = session.get(Agent, record.agent_id)

    return agent.name if agent else gone


def of(session, project):
    """The newest jobs done in this project, by agents and by outside tools alike."""
    agents = session.scalars(
        select(RunRecord)
        .where(RunRecord.folder == project.path, RunRecord.status != "discarded")
        .order_by(RunRecord.created_at.desc())
        .limit(MOST_JOBS)
    ).all()
    tools = session.scalars(
        select(ToolSession)
        .where(ToolSession.project_id == project.id, ToolSession.folder == project.path, ToolSession.deleted_at.is_(None))
        .order_by(ToolSession.created_at.desc())
        .limit(MOST_JOBS)
    ).all()

    return sorted([*agents, *tools], key=lambda record: record.created_at, reverse=True)[:MOST_JOBS]


def find(session, project, run_id):
    record = session.get(RunRecord, run_id)

    if record is not None and record.folder == project.path and record.status != "discarded":
        return record

    sitting = session.get(ToolSession, run_id)

    if sitting is None or sitting.project_id != project.id or sitting.folder != project.path or sitting.deleted_at is not None:
        raise LookupError("Job not found")

    return sitting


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
    by_tool = outside(record)

    return {
        "id": str(record.id), "agent_id": None if by_tool else str(record.agent_id), "agent": doer(session, record), "outside": by_tool,
        "goal": f"A sitting with {record.title}" if by_tool else record.goal, "status": record.status, "working": record.status == WORKING,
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

    return {"path": path, "before": old, "after": new, "cannot_show": old_problem or new_problem, "seen": after or ""}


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


def marks(session, project, path):
    """The lines of a file that an agent's job added or changed and the owner has not yet settled, for the editor to
    mark while the agent works and after. They are those of the newest such job. Nothing when no job has the file
    waiting."""
    records = of(session, project)

    if not records:
        return None

    snapshots = snapshots_of(project, records[0])
    present = snapshots.tree() if snapshots.available() else None

    for record in records:
        own = snapshots_of(project, record)
        found = next((item for item in files(own, record, present) if item["path"] == path), None)

        if found and found["state"] in ("added", "changed") and not found["accepted"] and found["text"]:
            first = span(own, record, present)[0]
            added, removed_after = own.changed_ranges(first["commit"], present, path)
            return {
                "job_id": str(record.id), "agent": doer(session, record, "An agent"), "working": record.status == WORKING,
                "lines": [list(run) for run in added], "removed_after": removed_after,
            }

    return None


def put_back_block(session, project, record, path, seen, was, now_at):
    """Puts one block of a file back as it was before the job and leaves the rest of the file as it is. was and now_at
    are the block's lines before the job and now, each as (first, last) with last 0 for none: a block the job added has
    no lines before, and one it removed has none now, and then first is the line it comes after. seen is what the file
    held when the block was shown: if the file has changed since, the lines no longer mean the same and nothing is
    done. The present is saved first, so it can be undone."""
    snapshots = snapshots_of(project, record)
    first, present, touched = touched_by(snapshots, record)

    if path not in touched:
        raise Refused(f"That job did not change {path}.")

    if locks.covering(snapshots.workspace, path):
        raise Refused(f"{path} is locked, so it is left as it is.")

    before = touched[path][0]
    after = snapshots.between(first["commit"], present).get(path, (before, before))[1]

    if (after or "") != seen:
        raise Refused("The file has changed since it was shown. Look at it again.")

    old = snapshots.contents(before).decode("utf-8-sig").splitlines(keepends=True) if before else []
    new = snapshots.contents(after).decode("utf-8-sig").splitlines(keepends=True) if after else []
    (was_first, was_last), (now_first, now_last) = was, now_at
    back = old[was_first - 1:was_last] if was_last else []
    head, tail = (new[:now_first - 1], new[now_last:]) if now_last else (new[:now_first], new[now_first:])

    if (was_last and not 1 <= was_first <= was_last <= len(old)) or (now_last and not 1 <= now_first <= now_last <= len(new)) or not 0 <= now_first <= len(new) + 1:
        raise Refused("That block is not in the file as it stands.")

    if head and back and not head[-1].endswith(("\n", "\r")):
        head[-1] += "\n"  # the file ended without a line break, and what goes back starts on a line of its own

    snapshots.take(f"before putting back part of {path}")
    target = snapshots.workspace / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join([*head, *back, *tail]), encoding="utf-8", newline="")
    record.updated_at = now()
    session.commit()


RESULT_CHARS = 20_000  # how much of what a step got back is shown


def steps(session, record):
    """Everything a job did, step by step, from what was saved as it ran: each tool it used, with what it was given and
    what came back, and each thing it said. This is the whole of it, not the few words the activity line has room for.
    An outside tool's steps are the ones it said it was about to take, for a tool that says."""
    if outside(record):
        return [
            {
                "kind": "tool", "seq": number, "id": str(number), "tool": step.get("tool"), "detail": next((str(value) for key, value in (step.get("arguments") or {}).items() if key in ("file_path", "path", "notebook_path")), ""),
                "arguments": step.get("arguments") or {}, "result": step.get("refused") or None, "cut": False,
                "status": "failed" if step.get("refused") else "ok", "note": "refused: locked" if step.get("refused") else "",
            }
            for number, step in enumerate(record.steps or [])
        ]

    rows = session.scalars(select(RunMessage).where(RunMessage.run_id == record.id).order_by(RunMessage.seq)).all()
    results = {row.data.get("tool_call_id"): str(row.data.get("content") or "") for row in rows if row.data.get("role") == "tool"}
    listed = []

    for row in rows:
        data = row.data

        if data.get("role") != "assistant":
            continue

        said = data.get("content")

        if isinstance(said, str) and said.strip():
            listed.append({"kind": "say", "seq": row.seq, "text": said.strip()})

        for call in data.get("tool_calls") or []:
            result = results.get(call.get("id"))
            ok, note = outcome_for(call.get("name"), result) if result is not None else (None, "still running")

            listed.append({
                "kind": "tool", "seq": row.seq, "id": call.get("id"), "tool": call.get("name"), "detail": detail_for(call.get("name"), call.get("arguments")),
                "arguments": call.get("arguments") or {}, "result": None if result is None else result[:RESULT_CHARS], "cut": bool(result) and len(result) > RESULT_CHARS,
                "status": "running" if result is None else "ok" if ok else "exited" if ok is None else "failed", "note": note,
            })

    return listed


# ---- what the owner did to the files after an agent last worked on them ----

MOST_TOLD_FILES = 12
MOST_TOLD_LINES = 40  # of what was removed from one file
TOLD_CHARS = 6000
OWNER_NOTE = (
    "Since you last worked in this project, the user has changed files themselves, or put changes of yours back. Their version is the one that stands. "
    "What you remember of these files is out of date: read a file again before you change it, and change it from what it holds now, never by writing your older copy over it. "
    "Do not put back anything listed here as removed, and do not undo their edits, unless they ask for exactly that in this conversation. "
    "If the job in front of you seems to need something they removed, say so and ask first."
)


def since_agent_worked(session, project, agent_id):
    """A note for an agent about to work in a project: which files the owner has changed since that agent's last job
    here ended, with the lines they took out. An agent carries its own copy of a file in what it remembers, and without
    this it writes that copy back, undoing the owner's work. Empty when nothing has changed or it cannot be known."""
    try:
        last = session.scalars(
            select(RunRecord)
            .where(RunRecord.folder == project.path, RunRecord.agent_id == agent_id, RunRecord.status.notin_((WORKING, "discarded")))
            .order_by(RunRecord.created_at.desc())
            .limit(5)
        ).all()

        for record in last:
            snapshots = snapshots_of(project, record)

            if not snapshots.available():
                return ""

            ends = [item for item in snapshots.numbers() if item["label"] == END_OF_JOB]

            if not ends:
                continue  # a chat that changed nothing has no end to measure from: the one before it does

            present = snapshots.tree()
            moved = snapshots.between(ends[-1]["tree"], present) if present else {}

            if not moved:
                return ""

            told = []

            for path, (before, after) in sorted(moved.items())[:MOST_TOLD_FILES]:
                if after is None:
                    told.append(f"- {path}: they deleted this file. Do not make it again.")
                    continue

                if before is None:
                    told.append(f"- {path}: they added this file.")
                    continue

                raw = snapshots.git("diff", "--no-color", "--no-ext-diff", "-U0", ends[-1]["tree"], present, "--", path, check=False).stdout.decode("utf-8", "replace")
                gone = [line[1:].rstrip() for line in raw.splitlines() if line.startswith("-") and not line.startswith("---") and line[1:].strip()]

                if gone:
                    more = f"\n    (and {len(gone) - MOST_TOLD_LINES} more lines)" if len(gone) > MOST_TOLD_LINES else ""
                    told.append(f"- {path}: they changed it, and removed these lines:\n" + "\n".join(f"    {line[:200]}" for line in gone[:MOST_TOLD_LINES]) + more)
                else:
                    told.append(f"- {path}: they changed it.")

            if len(moved) > MOST_TOLD_FILES:
                told.append(f"- and {len(moved) - MOST_TOLD_FILES} more files.")

            return (OWNER_NOTE + "\n" + "\n".join(told))[:TOLD_CHARS]
    except Exception:
        LOG.exception("Could not work out what the owner changed since an agent last worked")

    return ""
