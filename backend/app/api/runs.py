import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import guard, run_for
from app.persistence.database import get_session
from app.runtime import checkpoints
from app.runtime.approvals import approvals
from app.runtime.runs import runs

router = APIRouter()


# Async on purpose: stopping also answers any waiting approval, which lives on the event loop.
@router.get("/agents/{agent_id}/activity")
async def activity(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    guard(session, agent_id, user)
    run = runs.current(agent_id)

    return run.snapshot() if run else {"running": False, "steps": 0, "tool": None, "detail": None, "seconds": 0, "events": []}


@router.post("/agents/{agent_id}/stop", status_code=204)
async def stop(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    guard(session, agent_id, user)
    run = runs.current(agent_id)

    if run is None:
        raise HTTPException(status_code=404, detail="Nothing is running for that agent")

    run.stop.set()
    approvals.deny_agent(agent_id)


@router.get("/agents/{agent_id}/paused")
def paused_runs(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs of this agent that stopped part way and can be carried on, newest first."""
    guard(session, agent_id, user)
    return [
        {
            "id": str(record.id),
            "goal": record.goal,
            "status": record.status,
            "reason": record.reason,
            "conversation_id": str(record.conversation_id) if record.conversation_id else None,
            "updated_at": record.updated_at.isoformat(),
        }
        for record in checkpoints.resumable_runs(session, agent_id)
    ]


@router.post("/runs/{run_id}/discard", status_code=204)
def discard_run(run_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    record = run_for(session, run_id, user)

    if record.status not in checkpoints.RESUMABLE:
        raise HTTPException(status_code=409, detail="Only a paused run can be discarded.")

    checkpoints.discard(session, record)