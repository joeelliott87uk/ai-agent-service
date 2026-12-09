import uuid

from fastapi import APIRouter, HTTPException

from app.runtime.approvals import approvals
from app.runtime.runs import runs

router = APIRouter()


# Async on purpose: stopping also answers any waiting approval, which lives on the event loop.
@router.get("/agents/{agent_id}/activity")
async def activity(agent_id: uuid.UUID):
    run = runs.current(agent_id)

    return run.snapshot() if run else {"running": False, "steps": 0, "tool": None, "detail": None, "seconds": 0, "events": []}


@router.post("/agents/{agent_id}/stop", status_code=204)
async def stop(agent_id: uuid.UUID):
    run = runs.current(agent_id)

    if run is None:
        raise HTTPException(status_code=404, detail="Nothing is running for that agent")

    run.stop.set()
    approvals.deny_agent(agent_id)