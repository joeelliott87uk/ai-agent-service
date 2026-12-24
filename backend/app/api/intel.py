"""Code intelligence, as the Code page reaches it: what the editor is showing, and what is wrong with the code."""
import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import project_for
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import intel, terminals

router = APIRouter(dependencies=[Depends(from_this_app)])


class Shown(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)
    text: str = Field(max_length=intel.MOST_TEXT + 1)


class Wanted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(min_length=1, max_length=80)
    cols: int = Field(default=80, ge=2, le=terminals.MOST_COLS)
    rows: int = Field(default=24, ge=2, le=terminals.MOST_ROWS)


def refused(error):
    return HTTPException(status_code=422, detail=str(error))


@router.get("/projects/{project_id}/intel")
def read(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The languages this app understands, with whether each one's server is here, and everything wrong in the project."""
    project = project_for(session, project_id, user)

    return {"languages": intel.shown_languages(project), "problems": intel.problems(project)}


@router.put("/projects/{project_id}/intel/file")
async def show(project_id: uuid.UUID, body: Shown, session: Session = Depends(get_session), user=Depends(current_user)):
    """The editor shows this file, holding this text: saved or not, it is what the owner sees."""
    project = project_for(session, project_id, user)

    try:
        return await asyncio.to_thread(intel.show, project, body.path, body.text)
    except intel.Refused as error:
        raise refused(error)


@router.delete("/projects/{project_id}/intel/file", status_code=204)
def close(project_id: uuid.UUID, path: str, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    try:
        intel.close(project, path)
    except intel.Refused as error:
        raise refused(error)


class Asked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)
    method: str = Field(min_length=1, max_length=80)
    params: dict = Field(default_factory=dict)


class FileEdits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)
    edits: list[dict] = Field(max_length=5000)


class Edits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: list[FileEdits] = Field(min_length=1, max_length=500)


@router.post("/projects/{project_id}/intel/ask")
async def ask(project_id: uuid.UUID, body: Asked, session: Session = Depends(get_session), user=Depends(current_user)):
    """Something the editor asks about a place in a file: what a name is, where it is defined, what could come next."""
    project = project_for(session, project_id, user)

    try:
        return {"result": await asyncio.to_thread(intel.ask, project, body.path, body.method, body.params)}
    except intel.Refused as error:
        raise refused(error)


@router.post("/projects/{project_id}/intel/apply")
async def apply(project_id: uuid.UUID, body: Edits, session: Session = Depends(get_session), user=Depends(current_user)):
    """Makes changes a server worked out, such as a rename, to the files on disk."""
    project = project_for(session, project_id, user)

    try:
        return {"changed": await asyncio.to_thread(intel.apply, project, [item.model_dump() for item in body.files])}
    except intel.Refused as error:
        raise refused(error)


@router.post("/projects/{project_id}/intel/install", status_code=201)
def install(project_id: uuid.UUID, body: Wanted, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs a language server's install command in a terminal in the project."""
    project = project_for(session, project_id, user)

    try:
        return {"terminal": intel.install(project, body.language, body.cols, body.rows).shown()}
    except intel.Refused as error:
        raise refused(error)
