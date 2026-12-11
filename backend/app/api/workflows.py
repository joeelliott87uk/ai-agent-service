import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import workflow_for
from app.persistence.database import get_session
from app.persistence.models import Workflow, now

router = APIRouter(prefix="/workflows")

MAX_PHASES = 20


class Phase(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    instructions: str = Field(min_length=1, max_length=4000)
    gate: Literal["none", "approval", "command"] = "none"  # what must happen before the next phase starts
    command: str | None = Field(default=None, max_length=2000)  # for a command gate: it must exit with code 0

    @model_validator(mode="after")
    def command_goes_with_its_gate(self):
        if self.gate == "command" and not self.command:
            raise ValueError("a command gate needs the command to run")

        if self.gate != "command":
            self.command = None

        return self


class WorkflowIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    scope: str | None = Field(default=None, max_length=2000)
    phases: list[Phase] = Field(min_length=1, max_length=MAX_PHASES)
    max_changed_lines: int | None = Field(default=None, ge=1, le=100_000)  # the most lines a job may add and remove. Empty for no limit

    @field_validator("phases")
    @classmethod
    def phase_names_differ(cls, phases):
        names = [phase.name.lower() for phase in phases]

        if len(set(names)) != len(names):
            raise ValueError("every phase needs its own name")

        return phases


def shown(workflow):
    return {
        "id": str(workflow.id), "name": workflow.name, "description": workflow.description, "scope": workflow.scope,
        "phases": workflow.phases, "max_changed_lines": workflow.max_changed_lines, "updated_at": workflow.updated_at.isoformat(),
    }


def fields(body):
    return {
        "name": body.name, "description": body.description, "scope": body.scope or None,
        "phases": [phase.model_dump() for phase in body.phases], "max_changed_lines": body.max_changed_lines,
    }


@router.get("")
def list_workflows(session: Session = Depends(get_session), user=Depends(current_user)):
    mine = select(Workflow).order_by(Workflow.name, Workflow.created_at)

    if user is not None:
        mine = mine.where(Workflow.owner_id == user.id)

    return [shown(workflow) for workflow in session.scalars(mine)]


@router.post("", status_code=201)
def create_workflow(body: WorkflowIn, session: Session = Depends(get_session), user=Depends(current_user)):
    workflow = Workflow(owner_id=user.id if user else None, **fields(body))
    session.add(workflow)
    session.commit()

    return shown(workflow)


@router.get("/{workflow_id}")
def get_workflow(workflow_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    return shown(workflow_for(session, workflow_id, user))


@router.put("/{workflow_id}")
def update_workflow(workflow_id: uuid.UUID, body: WorkflowIn, session: Session = Depends(get_session), user=Depends(current_user)):
    """Changes a workflow. A run already following it keeps the copy it started with."""
    workflow = workflow_for(session, workflow_id, user)

    for key, value in fields(body).items():
        setattr(workflow, key, value)

    workflow.updated_at = now()
    session.commit()

    return shown(workflow)


@router.delete("/{workflow_id}", status_code=204)
def delete_workflow(workflow_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    session.delete(workflow_for(session, workflow_id, user))
    session.commit()
