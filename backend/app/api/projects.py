import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import agent_for
from app.persistence.database import get_session
from typing import Literal

from app.runtime import code_settings, folders, intel, projects, terminals

router = APIRouter()


class OpenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)
    name: str | None = Field(default=None, max_length=projects.NAME_CHARS)


class RenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=projects.NAME_CHARS)


class SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)
    content: str = Field(max_length=projects.MOST_EDITED_BYTES)
    version: str | None = None  # what the file looked like when it was opened. None saves over whatever is there
    bom: bool = False
    create: bool = False  # a new file, which must not be there yet


class PathRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)


class MoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1, max_length=1000)
    target: str = Field(min_length=1, max_length=1000)


class RestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=32, max_length=32)


class CodeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme: Literal[code_settings.THEMES] = code_settings.DEFAULTS["theme"]
    font_size: int = Field(default=code_settings.DEFAULTS["font_size"], ge=8, le=40)
    tab_size: int = Field(default=code_settings.DEFAULTS["tab_size"], ge=1, le=8)
    word_wrap: bool = code_settings.DEFAULTS["word_wrap"]
    minimap: bool = code_settings.DEFAULTS["minimap"]
    autosave: bool = code_settings.DEFAULTS["autosave"]  # save a file a moment after typing in it stops
    assist_model: str = Field(default=code_settings.DEFAULTS["assist_model"], max_length=200)  # the model that suggests and rewrites in the editor. None chosen, neither is offered
    format_on_save: bool = code_settings.DEFAULTS["format_on_save"]  # format a file with its language's formatter each time it is saved with Ctrl+S
    type_checking: Literal[code_settings.CHECKING] = code_settings.DEFAULTS["type_checking"]  # how hard a type checker looks: off marks only what is certainly wrong
    suggest: bool = code_settings.DEFAULTS["suggest"]  # suggest what comes next while typing. Each suggestion is a paid question to that model, so it is off until asked for


class LockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paths: list[str] = Field(max_length=projects.MOST_LOCKS)  # the whole list. An empty one unlocks everything


def owner_of(user):
    return user.id if user else None


def project_for(session, project_id, user):
    try:
        return projects.find(session, project_id, owner_of(user))
    except LookupError:
        raise HTTPException(status_code=404, detail="Project not found")


def refused(error):
    return HTTPException(status_code=422, detail=str(error))


@router.get("/projects")
def list_projects(session: Session = Depends(get_session), user=Depends(current_user)):
    return projects.listing(session, owner_of(user))


@router.post("/projects", status_code=201)
def open_project(body: OpenRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Opens a folder on this computer as a project. Opening one that is already a project only moves it to the top."""
    try:
        return projects.shown(session, projects.open_folder(session, owner_of(user), body.path, body.name))
    except folders.Refused as error:
        raise refused(error)


@router.get("/projects/{project_id}")
def get_project(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    return projects.shown(session, project_for(session, project_id, user))


@router.put("/projects/{project_id}")
def rename_project(project_id: uuid.UUID, body: RenameRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    try:
        return projects.shown(session, projects.rename(session, project, body.name))
    except folders.Refused as error:
        raise refused(error)


@router.delete("/projects/{project_id}", status_code=204)
def close_project(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Closes the project. The folder itself and everything in it stay exactly as they are."""
    project = project_for(session, project_id, user)

    terminals.close_all(project.id)
    projects.close(session, project)


@router.put("/projects/{project_id}/agents/{agent_id}")
def let_agent_in(project_id: uuid.UUID, agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)
    agent = agent_for(session, agent_id, user)

    try:
        projects.let_in(session, project, agent)
    except LookupError:
        raise HTTPException(status_code=404, detail="Agent not found")
    except folders.Refused as error:
        raise refused(error)

    return projects.shown(session, project)


@router.delete("/projects/{project_id}/agents/{agent_id}")
def take_agent_out(project_id: uuid.UUID, agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)
    agent = agent_for(session, agent_id, user)

    try:
        projects.take_out(session, project, agent)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error))

    return projects.shown(session, project)


@router.get("/projects/{project_id}/files")
def list_project_files(project_id: uuid.UUID, path: str = "", session: Session = Depends(get_session), user=Depends(current_user)):
    """The files and folders in one folder of the project, so the owner can pick what to lock. It shows names and sizes only."""
    project = project_for(session, project_id, user)

    try:
        return projects.entries(project, path)
    except folders.Refused as error:
        raise refused(error)


@router.get("/projects/{project_id}/file")
def read_project_file(project_id: uuid.UUID, path: str, session: Session = Depends(get_session), user=Depends(current_user)):
    """One text file of the project, for the owner's editor."""
    project = project_for(session, project_id, user)

    try:
        return projects.read_file(project, path)
    except folders.Refused as error:
        raise refused(error)


@router.put("/projects/{project_id}/file")
def save_project_file(project_id: uuid.UUID, body: SaveRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Saves a file from the owner's editor. A file that changed on disk since it was opened is not saved over: the answer is 409."""
    project = project_for(session, project_id, user)

    try:
        return projects.write_file(project, body.path, body.content, body.version, body.bom, body.create)
    except projects.Changed as error:
        raise HTTPException(status_code=409, detail=str(error))
    except folders.Refused as error:
        raise refused(error)


@router.post("/projects/{project_id}/folder", status_code=201)
def make_project_folder(project_id: uuid.UUID, body: PathRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    try:
        return projects.make_folder(project, body.path)
    except folders.Refused as error:
        raise refused(error)


@router.post("/projects/{project_id}/move")
def move_in_project(project_id: uuid.UUID, body: MoveRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Renames or moves a file or folder inside the project, for its owner. Its locks move with it."""
    project = project_for(session, project_id, user)

    try:
        return {**projects.move(session, project, body.source, body.target), "project": projects.shown(session, project)}
    except folders.Refused as error:
        raise refused(error)


@router.post("/projects/{project_id}/delete")
def delete_from_project(project_id: uuid.UUID, body: PathRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Deletes a file or folder for the owner. It is kept for a week and can be put back with the id this answers."""
    project = project_for(session, project_id, user)

    try:
        return projects.delete(project, body.path)
    except folders.Refused as error:
        raise refused(error)


@router.post("/projects/{project_id}/restore")
def restore_to_project(project_id: uuid.UUID, body: RestoreRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    try:
        return projects.restore(project, body.id)
    except folders.Refused as error:
        raise refused(error)


@router.get("/settings/code")
def get_code_settings(session: Session = Depends(get_session), user=Depends(current_user)):
    return intel.choose(code_settings.load(session, owner_of(user)))


@router.put("/settings/code")
def set_code_settings(body: CodeSettings, session: Session = Depends(get_session), user=Depends(current_user)):
    return intel.choose(code_settings.save(session, owner_of(user), body.model_dump()))


@router.get("/projects/{project_id}/find")
def find_project_files(project_id: uuid.UUID, query: str = "", session: Session = Depends(get_session), user=Depends(current_user)):
    """The files whose path matches what was typed, best first, so one can be opened by name."""
    return projects.find_files(project_for(session, project_id, user), query[:200])


@router.put("/projects/{project_id}/locks")
def set_locks(project_id: uuid.UUID, body: LockRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Sets which files and folders in the project no agent may change, move or delete. It takes effect at once, also for a job that is running."""
    project = project_for(session, project_id, user)

    try:
        projects.lock(session, project, body.paths)
    except folders.Refused as error:
        raise refused(error)

    return projects.shown(session, project)
