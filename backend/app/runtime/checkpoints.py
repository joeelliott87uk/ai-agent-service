import json
import logging
import os
from pathlib import Path
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import Agent, JobCost, RunMessage, RunRecord, now
from app.runtime import loop as agent_loop
from app.runtime.loop import SCREENSHOT_TEXT, compact, env_int, forget_thinking, roll_over_due
from app.runtime.types import ToolCall

RESUMABLE = ("paused", "stopped")
RETRYABLE = ("rate_limit", "unavailable")  # trouble that usually passes by itself, so a run that hit it can carry on later
KEEP_DAYS = {"finished": 7, "discarded": 7, "stopped": 7, "paused": 30}  # how long each kind of run is kept, in days

LOG = logging.getLogger("uvicorn.error")

INTERRUPTED_CALL_TEXT = (
    "Error: the run was interrupted while this call was in progress, so it may or may not have completed. "
    "Check what it did before you repeat it."
)
SERVER_STOPPED_TEXT = "The server stopped while this was running."
FAILED_TEXT = "The run failed unexpectedly. The server log has the details."
RESUMED_TEXT = (
    "The run was interrupted and has now been resumed from its last saved step. "
    "Anything that was in progress when it stopped may not have finished, so check before repeating it, then carry on with the goal."
)


def plain(value):
    """A copy that is safe to store as JSON. Model replies hold provider objects, which are turned into plain data."""
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", exclude_none=True)

    return json.loads(json.dumps(value, default=str))


def encode(message):
    data = dict(message)

    if data.get("images") and data.get("content") == SCREENSHOT_TEXT:
        # A screenshot is large and useless once it is old, so only a note of it is kept
        data["images"] = []
        data["content"] = "A screenshot was taken here."

    if data.get("tool_calls"):
        data["tool_calls"] = [{"id": call.id, "name": call.name, "arguments": call.arguments} for call in data["tool_calls"]]

    if data.get("raw"):
        data["raw"] = [plain(item) for item in data["raw"]]

    return plain(data)


def decode(data):
    message = dict(data)

    if message.get("tool_calls"):
        message["tool_calls"] = [ToolCall(**call) for call in message["tool_calls"]]

    return message


def begin_run(engine, agent_id, conversation_id, goal, folder=None):
    """Writes down that a run has started, and returns its id."""
    with Session(engine) as own:
        record = RunRecord(agent_id=agent_id, conversation_id=conversation_id, goal=goal, status="running", folder=folder)
        own.add(record)
        own.commit()

        return record.id


def auto_resume_enabled():
    return os.getenv("AUTO_RESUME", "on").strip().lower() not in ("off", "0", "false", "no")


def may_resume_alone(agent):
    """Only an autonomous agent, which is already trusted to work without anyone watching, carries on by itself."""
    return auto_resume_enabled() and agent is not None and bool(agent.autonomous)


def retry_time(agent, status, result):
    """When a run that paused because of passing trouble should try again by itself. Running out of credit, a rejected
    key and a run that was stopped are left for a person, because trying again would not help or was not wanted."""
    if status != "paused" or getattr(result, "kind", None) not in RETRYABLE or not may_resume_alone(agent):
        return None

    return now() + timedelta(seconds=env_int("AUTO_RESUME_DELAY_SECONDS", 300))


def due_for_resume(session):
    """Paused runs whose time to carry on by themselves has come, unless they have already done so too often."""
    if not auto_resume_enabled():
        return []

    return session.scalars(
        select(RunRecord)
        .where(
            RunRecord.status == "paused",
            RunRecord.resume_after.is_not(None),
            RunRecord.resume_after <= now(),
            RunRecord.auto_resumes < env_int("AUTO_RESUME_LIMIT", 3),
        )
        .order_by(RunRecord.resume_after)
    ).all()


def note_auto_resume(session, record):
    record.auto_resumes += 1
    record.resume_after = None
    session.commit()


def set_status(engine, run_id, status, reason=None, conversation_id=None, saved_turn=None, resume_after=None):
    with Session(engine) as own:
        record = own.get(RunRecord, run_id)

        if record is None:
            return

        record.status = status
        record.reason = reason
        record.resume_after = resume_after
        record.updated_at = now()

        if conversation_id is not None:
            record.conversation_id = conversation_id

        if saved_turn is not None:
            record.saved_turn = saved_turn

        own.commit()


def status_for(result):
    """What a finished run is called: done, paused because the API failed, or stopped for another reason."""
    reason = getattr(result, "stop_reason", None)

    if reason is None:
        return "finished", None

    if reason == "paused":
        return "paused", getattr(result, "reason", None) or result.text

    return "stopped", result.text


class Checkpointer:
    """Saves a run's messages to the database as it goes, so a crash, a restart or a failed request loses at most one step."""

    def __init__(self, engine, run_id, saved=0):
        self.engine = engine
        self.run_id = run_id
        self.saved = saved

    def save(self, messages):
        """Adds the messages that are new. Saved messages are never changed, so the archive keeps every word,
        even though what is sent to the model is shortened as the run goes on."""
        with Session(self.engine) as own:
            for seq in range(self.saved, len(messages)):
                own.add(RunMessage(run_id=self.run_id, seq=seq, data=encode(messages[seq])))

            record = own.get(RunRecord, self.run_id)

            if record is not None:
                record.updated_at = now()

            own.commit()

        self.saved = max(self.saved, len(messages))


def load_messages(engine, run_id):
    with Session(engine) as own:
        rows = own.scalars(select(RunMessage).where(RunMessage.run_id == run_id).order_by(RunMessage.seq)).all()

        return [decode(row.data) for row in rows]


def close_open_calls(messages):
    """Gives every tool call that never got a result a note saying so. Such a call is never run again by itself,
    because it may already have done its work, like opening a pull request. The model decides what to do."""
    last = next((m for m in reversed(messages) if m["role"] == "assistant" and m.get("tool_calls")), None)

    if last is None:
        return 0

    answered = {m["tool_call_id"] for m in messages if m["role"] == "tool"}
    open_calls = [call for call in last["tool_calls"] if call.id not in answered]

    for call in open_calls:
        messages.append({"role": "tool", "tool_call_id": call.id, "content": INTERRUPTED_CALL_TEXT})

    return len(open_calls)


def loop_limit():
    return agent_loop.ROLL_OVER_CHARS


def resume_state(engine, run_id):
    """The saved messages of a run, ready to be handed back to the model, and a Checkpointer that carries on saving them."""
    messages = load_messages(engine, run_id)
    saved = len(messages)

    close_open_calls(messages)

    if roll_over_due(messages):  # the archive is whole, so a long run is rolled over again here, as it was before it stopped
        compact(messages, loop_limit() // 2)

    forget_thinking(messages)  # a resumed run may have a changed system prompt or tool list, which the model's signed reasoning would not survive
    messages.append({"role": "user", "content": RESUMED_TEXT})

    return messages, Checkpointer(engine, run_id, saved=saved)


def resumable_boards(session):
    """The task boards of every run that can still be resumed."""
    return list(session.scalars(select(RunRecord.team).where(RunRecord.status.in_(RESUMABLE), RunRecord.team.is_not(None))))


def resumable_runs(session, agent_id, limit=10):
    return session.scalars(
        select(RunRecord)
        .where(RunRecord.agent_id == agent_id, RunRecord.status.in_(RESUMABLE))
        .order_by(RunRecord.updated_at.desc())
        .limit(limit)
    ).all()


def forget_snapshots(record):
    """Drops the workspace snapshots a run took. It never gets in the way of clearing the run itself."""
    try:
        from app.runtime import folders
        from app.tools.workspace_tools import agent_workspace

        workspace = Path(record.folder) if record.folder else agent_workspace(record.agent_id)

        if workspace.exists():
            folders.snapshots_for(record.agent_id, workspace, record.id).forget()
    except Exception:
        LOG.exception("Could not drop a run's snapshots")


def discard(session, record):
    """Gives up on a run. Its saved messages are cleared to free the space."""
    forget_snapshots(record)
    record.messages.clear()
    record.status = "discarded"
    record.updated_at = now()
    session.commit()


def recover_interrupted(session):
    """Runs still marked as running when the server starts were cut off by it stopping, so they are paused, ready to resume."""
    cut_off = session.scalars(select(RunRecord).where(RunRecord.status == "running")).all()

    for record in cut_off:
        record.status = "paused"
        record.reason = SERVER_STOPPED_TEXT
        record.resume_after = now() if may_resume_alone(session.get(Agent, record.agent_id)) else None
        record.updated_at = now()

    for line in session.scalars(select(JobCost).where(JobCost.status == "running")).all():
        line.status = "interrupted"  # what it had spent by then is already on the line, saved as the run went

    session.commit()

    return len(cut_off)


def prune(session):
    """Clears away old runs, so saved messages do not pile up. A run that is still waiting to be resumed is kept longest."""
    removed = 0

    for status, days in KEEP_DAYS.items():
        old = session.scalars(select(RunRecord).where(RunRecord.status == status, RunRecord.updated_at < now() - timedelta(days=days))).all()

        for record in old:
            forget_snapshots(record)
            session.delete(record)

        removed += len(old)

    session.commit()

    return removed
