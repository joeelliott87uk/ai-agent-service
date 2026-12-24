"""A model's help inside the editor, as the page asks for it: what comes next at the cursor, and a selection rewritten."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import owner_of, project_for
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import code_settings, inline

router = APIRouter(dependencies=[Depends(from_this_app)])  # each of these spends money, so only this app's own pages may ask

MOST_SENT = 200_000


class Around(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)
    before: str = Field(default="", max_length=MOST_SENT)
    after: str = Field(default="", max_length=MOST_SENT)


class Rewrite(Around):
    selected: str = Field(max_length=MOST_SENT)
    instruction: str = Field(min_length=1, max_length=4000)


def model_of(session, user):
    return code_settings.load(session, owner_of(user))["assist_model"]


@router.post("/projects/{project_id}/suggest")
async def suggest(project_id: uuid.UUID, body: Around, session: Session = Depends(get_session), user=Depends(current_user)):
    project_for(session, project_id, user)

    try:
        return {"text": await inline.complete(session, model_of(session, user), body.path, body.before, body.after, owner_of(user))}
    except inline.Refused as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.post("/projects/{project_id}/rewrite")
async def rewrite(project_id: uuid.UUID, body: Rewrite, session: Session = Depends(get_session), user=Depends(current_user)):
    project_for(session, project_id, user)

    try:
        return {"text": await inline.edit(session, model_of(session, user), body.path, body.before, body.selected, body.after, body.instruction, owner_of(user))}
    except inline.Refused as error:
        raise HTTPException(status_code=422, detail=str(error))
