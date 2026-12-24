import logging

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.persistence.models import Agent, RunRecord, Workflow
from app.runtime import checkpoints, folders
from app.runtime.snapshots import END_OF_JOB
from app.runtime.workflows import WorkflowRun, snapshot

log = logging.getLogger(__name__)


def start_run(session, request, agent, conversation, text):
    """Writes down that a run is starting, or picks an earlier one up where it stopped.

    Returns the run's id, the saved messages to carry on from (None for a new run), the Checkpointer that saves
    the run as it goes, whether the question is already in the conversation, and the folder the run works in."""
    engine = session.get_bind()

    if request.resume_run is None:
        workspace = folders.working_folder(session, agent.id)
        trusted_folder = None if folders.own(agent.id, workspace) else str(workspace)
        run_id = checkpoints.begin_run(engine, agent.id, conversation.id if conversation else None, text, trusted_folder)

        return run_id, None, checkpoints.Checkpointer(engine, run_id), False, workspace

    record = session.get(RunRecord, request.resume_run)

    if record is None or record.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="Run not found")

    if record.status not in checkpoints.RESUMABLE:
        raise HTTPException(status_code=409, detail="That run is not paused, so there is nothing to resume.")

    try:
        workspace = folders.run_folder(session, record)  # a run carries on where it worked, whatever folder is in use now
    except folders.Refused as error:
        raise HTTPException(status_code=409, detail=str(error))

    messages, checkpoint = checkpoints.resume_state(engine, record.id)

    if checkpoint.saved == 0:
        raise HTTPException(status_code=409, detail="Nothing was saved for that run, so it cannot be resumed.")

    saved_turn = bool(record.saved_turn and conversation is not None)
    checkpoints.set_status(engine, record.id, "running", None)

    return record.id, messages, checkpoint, saved_turn, workspace


def workflow_run(session, request, run_id, workspace, changed_lines=None):
    """The workflow a run follows, or None. A new run takes a copy of the workflow it was asked to follow. A resumed run
    carries on with the copy it already has, in the phase it had reached, whatever has happened to the workflow since."""
    engine = session.get_bind()

    if request.resume_run is None and request.workflow_id is not None:
        chosen = session.get(Workflow, request.workflow_id)

        if chosen is None:
            raise HTTPException(status_code=404, detail="Workflow not found")

        copy = snapshot(chosen)

        if request.max_changed_lines is not None:
            copy["max_changed_lines"] = request.max_changed_lines or None  # this job's own limit. 0 lifts the limit for this job

        with Session(engine) as own:
            record = own.get(RunRecord, run_id)
            record.workflow = copy
            record.phase = 0
            own.commit()

    return saved_workflow(engine, run_id, workspace, changed_lines)


def saved_workflow(engine, run_id, workspace, changed_lines=None):
    """The workflow saved with a run, in the phase it has reached, or None when it has none."""
    with Session(engine) as own:
        record = own.get(RunRecord, run_id)
        copy, phase = (record.workflow, record.phase) if record is not None else (None, 0)

    if not copy:
        return None

    def save(reached):
        with Session(engine) as own:
            saved = own.get(RunRecord, run_id)

            if saved is not None:
                saved.phase = reached
                own.commit()

    return WorkflowRun(copy, phase, save, workspace, changed_lines=changed_lines)


def adopt_workflow(session, run_id, definition, workspace, changed_lines=None):
    """Puts a workflow an agent proposed, and the user approved, in force for a run. It is saved with the run exactly like
    one the user chose, so a resumed run carries on in it."""
    engine = session.get_bind()

    with Session(engine) as own:
        record = own.get(RunRecord, run_id)
        record.workflow = definition
        record.phase = 0
        own.commit()

    return saved_workflow(engine, run_id, workspace, changed_lines)


def team_board(session, run_id):
    """The saved task board of a run that leads a team, and the function that saves it as it changes."""
    engine = session.get_bind()

    with Session(engine) as own:
        record = own.get(RunRecord, run_id)
        board = list(record.team or []) if record is not None else []

    def save(parts):
        with Session(engine) as own:
            saved = own.get(RunRecord, run_id)

            if saved is not None:
                saved.team = parts
                own.commit()

    return board, save


def team_notes(session, run_id):
    """The saved project notes of a run that leads a team, and the function that saves them as they are added to."""
    engine = session.get_bind()

    with Session(engine) as own:
        record = own.get(RunRecord, run_id)
        notes = list(record.team_notes or []) if record is not None else []

    def save(notes):
        with Session(engine) as own:
            saved = own.get(RunRecord, run_id)

            if saved is not None:
                saved.team_notes = notes
                own.commit()

    return notes, save


def image_count(session, run_id, free):
    """How many images a run may make and has made, and the function that saves that as it changes. A new run starts with
    the number the owner lets a job make without asking."""
    engine = session.get_bind()

    with Session(engine) as own:
        record = own.get(RunRecord, run_id)
        state = dict(record.images) if record is not None and record.images else {"allowed": int(free), "used": 0}

    def save(state):
        with Session(engine) as own:
            saved = own.get(RunRecord, run_id)

            if saved is not None:
                saved.images = state
                own.commit()

    return state, save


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


def close_job(snapshots):
    """Saves the folder as a run leaves it, when the run changed anything, so that what it changed has an end as well as
    a start. That is what lets the owner review one job's changes apart from whatever came after. Never stops anything."""
    try:
        if snapshots.available() and snapshots.numbers():
            snapshots.take(END_OF_JOB)
    except Exception:
        log.exception("Could not save the end of a job")
