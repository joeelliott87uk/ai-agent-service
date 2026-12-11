import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import agent_for
from app.persistence.database import get_session
from app.runtime import folders

router = APIRouter()


class TrustRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)
    trusted: bool  # the owner's own answer to "do you trust this folder?". Nothing is added without a yes


class UseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder_id: uuid.UUID | None  # None sends the agent back to its own workspace


class FolderSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_folders: int = Field(default=folders.DEFAULTS["max_folders"], ge=1, le=20)


def refused(error):
    return HTTPException(status_code=422, detail=str(error))


@router.get("/folders/browse")
def browse_folders(path: str = "", user=Depends(current_user)):
    """The folders on this computer, one level at a time, so one can be picked. It shows folder names only."""
    try:
        return folders.browse(path)
    except folders.Refused as error:
        raise refused(error)


@router.get("/agents/{agent_id}/folders")
def list_trusted_folders(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    return folders.listing(session, agent_for(session, agent_id, user))


@router.post("/agents/{agent_id}/folders", status_code=201)
def trust_folder(agent_id: uuid.UUID, body: TrustRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    agent = agent_for(session, agent_id, user)

    if not body.trusted:
        raise HTTPException(status_code=422, detail="A folder is only added when you say you trust it.")

    try:
        folders.trust(session, agent, body.path)
    except folders.Refused as error:
        raise refused(error)

    return folders.listing(session, agent)


@router.put("/agents/{agent_id}/folders/use")
def use_folder(agent_id: uuid.UUID, body: UseRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    agent = agent_for(session, agent_id, user)

    try:
        folders.use(session, agent, body.folder_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Folder not found")

    return folders.listing(session, agent)


@router.delete("/agents/{agent_id}/folders/{folder_id}")
def forget_folder(agent_id: uuid.UUID, folder_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Ends the trust. The folder itself and everything in it stay exactly as they are."""
    agent = agent_for(session, agent_id, user)

    try:
        folders.forget(session, agent, folder_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Folder not found")

    return folders.listing(session, agent)


@router.get("/settings/folders")
def get_folder_settings(session: Session = Depends(get_session), user=Depends(current_user)):
    return folders.load(session, user.id if user else None)


@router.put("/settings/folders")
def set_folder_settings(body: FolderSettings, session: Session = Depends(get_session), user=Depends(current_user)):
    return folders.save(session, user.id if user else None, body.model_dump())
