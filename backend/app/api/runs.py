import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import guard, run_for
from app.persistence.database import get_session
from app.runtime import checkpoints
from app.runtime.approvals import approvals
from app.runtime.runs import hear, runs

from sqlalchemy import select

from app.persistence.models import JobCost

router = APIRouter()


# Async on purpose: stopping also answers any waiting approval, which lives on the event loop.
@router.get("/agents/{agent_id}/activity")
async def activity(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    guard(session, agent_id, user)
    run = runs.current(agent_id)

    return run.snapshot() if run else {"running": False, "steps": 0, "tool": None, "detail": None, "seconds": 0, "events": []}


class Said(BaseModel):
    message: str


@router.post("/agents/{agent_id}/say")
async def say(agent_id: uuid.UUID, body: Said, session: Session = Depends(get_session), user=Depends(current_user)):
    """Tell a working agent something without stopping it. It hears it at its next step."""
    guard(session, agent_id, user)
    run = runs.current(agent_id)

    if run is None:
        raise HTTPException(status_code=404, detail="Nothing is running for that agent, so send it as an ordinary message.")

    try:
        return {"waiting": hear(run, body.message)}
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.post("/agents/{agent_id}/stop", status_code=204)
async def stop(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    guard(session, agent_id, user)
    run = runs.current(agent_id)

    if run is None:
        raise HTTPException(status_code=404, detail="Nothing is running for that agent")

    run.stop.set()
    approvals.deny_agent(agent_id)


def spent_by(session, run_id):
    lines = session.scalars(select(JobCost).where(JobCost.run_id == run_id)).all()

    return round(sum(line.dollars or 0 for line in lines), 6) if any(line.requests or line.dollars for line in lines) else None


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
            "spent": spent_by(session, record.id),  # dollars so far, across every stretch of the run. None when no cost is known
        }
        for record in checkpoints.resumable_runs(session, agent_id)
    ]


@router.post("/runs/{run_id}/discard", status_code=204)
def discard_run(run_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    record = run_for(session, run_id, user)

    if record.status not in checkpoints.RESUMABLE:
        raise HTTPException(status_code=409, detail="Only a paused run can be discarded.")

    checkpoints.discard(session, record)