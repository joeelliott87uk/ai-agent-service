import logging

from fastapi import HTTPException

from app.persistence.models import Agent, RunRecord
from app.runtime import checkpoints

log = logging.getLogger(__name__)


def start_run(session, request, agent, conversation, text):
    """Writes down that a run is starting, or picks an earlier one up where it stopped.

    Returns the run's id, the saved messages to carry on from (None for a new run), the Checkpointer that saves
    the run as it goes, and whether the question is already in the conversation."""
    engine = session.get_bind()

    if request.resume_run is None:
        run_id = checkpoints.begin_run(engine, agent.id, conversation.id if conversation else None, text)

        return run_id, None, checkpoints.Checkpointer(engine, run_id), False

    record = session.get(RunRecord, request.resume_run)

    if record is None or record.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="Run not found")

    if record.status not in checkpoints.RESUMABLE:
        raise HTTPException(status_code=409, detail="That run is not paused, so there is nothing to resume.")

    messages, checkpoint = checkpoints.resume_state(engine, record.id)

    if checkpoint.saved == 0:
        raise HTTPException(status_code=409, detail="Nothing was saved for that run, so it cannot be resumed.")

    saved_turn = bool(record.saved_turn and conversation is not None)
    checkpoints.set_status(engine, record.id, "running", None)

    return record.id, messages, checkpoint, saved_turn


def finish_run(session, run_id, conversation_id, result):
    """Records how a run ended, and returns that for the reply."""
    status, reason = checkpoints.status_for(result)
    record = session.get(RunRecord, run_id)
    agent = session.get(Agent, record.agent_id) if record else None
    again = checkpoints.retry_time(agent, status, result)
    checkpoints.set_status(
        session.get_bind(), run_id, status, reason, conversation_id=conversation_id, saved_turn=True, resume_after=again,
    )

    return {"id": str(run_id), "status": status, "reason": reason}


def give_up(session, run_id):
    """A run that crashed is not lost: what it had done is saved, and it can be resumed. Never hides the crash itself."""
    try:
        checkpoints.set_status(session.get_bind(), run_id, "paused", checkpoints.FAILED_TEXT)
    except Exception:
        log.exception("Could not mark a crashed run as paused")