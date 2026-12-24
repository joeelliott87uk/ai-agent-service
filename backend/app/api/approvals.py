import base64
import binascii
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import guard
from app.persistence.database import get_session
from app.api.projects import project_for
from app.runtime import folders, outside
from app.runtime import images as job_images
from app.runtime.approvals import REASON_CHARS, approvals

router = APIRouter()


class Given(BaseModel):
    name: str = Field(max_length=200)
    data: str  # the file, base64


class Pictures(BaseModel):
    files: list[Given] = Field(min_length=1, max_length=job_images.MOST_GIVEN)


class PhaseEdit(BaseModel):
    """One change to a phase of a proposed workflow, made by the user before they approve it."""

    index: int = Field(ge=0, le=100)
    name: str | None = Field(default=None, max_length=80)
    instructions: str | None = Field(default=None, max_length=4000)
    review: bool | None = None  # whether the job stops for the user's review when this phase is done
    remove: bool = False


class Decision(BaseModel):
    approved: bool
    remember: bool = False
    reason: str | None = Field(default=None, max_length=REASON_CHARS)  # why not, which the agent is told
    edits: list[PhaseEdit] = Field(default_factory=list, max_length=60)  # changes to a proposed workflow's phases, made as it is approved


# These are async on purpose: the waiting chat request lives on the event loop, so it must be answered from there.
@router.get("/agents/{agent_id}/approvals")
async def list_approvals(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    guard(session, agent_id, user)

    return approvals.pending(agent_id)


@router.post("/approvals/{approval_id}", status_code=204)
async def decide(approval_id: str, decision: Decision, session: Session = Depends(get_session), user=Depends(current_user)):
    waiting = approvals.items.get(approval_id)

    if waiting is not None:
        sitting = outside.asked_by(waiting.agent_id)  # an outside tool's question is answered by the owner of the project it runs in

        if sitting is not None:
            project_for(session, sitting.project_id, user)
        else:
            guard(session, waiting.agent_id, user)  # only the owner of the agent that is asking may answer

    if not approvals.decide(approval_id, decision.approved, decision.remember, decision.reason, [edit.model_dump() for edit in decision.edits]):
        raise HTTPException(status_code=404, detail="That approval is no longer waiting")


@router.post("/approvals/{approval_id}/pictures")
async def give_pictures(approval_id: str, body: Pictures, session: Session = Depends(get_session), user=Depends(current_user)):
    """The user's own photographs and logo, dropped onto the card that asks how many images a job may make. They are
    saved into the project, and the job is told of them when the card is approved."""
    waiting = approvals.items.get(approval_id)

    if waiting is None or waiting.tool != "propose_images":
        raise HTTPException(status_code=404, detail="That card is no longer waiting")

    guard(session, waiting.agent_id, user)

    try:
        files = [(item.name, base64.b64decode(item.data.split(",", 1)[-1], validate=False)) for item in body.files]
        saved = job_images.give(waiting.agent_id, folders.working_folder(session, waiting.agent_id), files)
    except (ValueError, binascii.Error) as error:
        raise HTTPException(status_code=422, detail=str(error))

    return {"saved": saved}
