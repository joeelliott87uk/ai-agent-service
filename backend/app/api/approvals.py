import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.runtime.approvals import approvals

router = APIRouter()


class Decision(BaseModel):
    approved: bool


# These are async on purpose: the waiting chat request lives on the event loop, so it must be answered from there.
@router.get("/agents/{agent_id}/approvals")
async def list_approvals(agent_id: uuid.UUID):
    return approvals.pending(agent_id)


@router.post("/approvals/{approval_id}", status_code=204)
async def decide(approval_id: str, decision: Decision):
    if not approvals.decide(approval_id, decision.approved):
        raise HTTPException(status_code=404, detail="That approval is no longer waiting")