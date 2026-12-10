import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import guard
from app.persistence.database import get_session
from app.runtime.approvals import approvals

router = APIRouter()


class Decision(BaseModel):
    approved: bool
    remember: bool = False


# These are async on purpose: the waiting chat request lives on the event loop, so it must be answered from there.
@router.get("/agents/{agent_id}/approvals")
async def list_approvals(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    guard(session, agent_id, user)

    return approvals.pending(agent_id)


@router.post("/approvals/{approval_id}", status_code=204)
async def decide(approval_id: str, decision: Decision, session: Session = Depends(get_session), user=Depends(current_user)):
    waiting = approvals.items.get(approval_id)

    if waiting is not None:
        guard(session, waiting.agent_id, user)  # only the owner of the agent that is asking may answer

    if not approvals.decide(approval_id, decision.approved, decision.remember):
        raise HTTPException(status_code=404, detail="That approval is no longer waiting")