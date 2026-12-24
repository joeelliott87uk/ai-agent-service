"""Signing in to where the owner's repositories live, putting a project there and bringing one down, as the page reaches it."""
import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import owner_of, project_for
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import folders, git_host, projects

router = APIRouter(dependencies=[Depends(from_this_app)])


class Publish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    private: bool = True


class Clone(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo: str = Field(min_length=3, max_length=200)
    where: str = Field(min_length=1, max_length=1000)  # the folder it is brought down into, as a folder of its own


def refused(error):
    return HTTPException(status_code=422, detail=str(error))


@router.get("/github")
async def read(fresh: bool = False, user=Depends(current_user)):
    """Whether the owner is signed in to GitHub in this app, and as whom."""
    return await asyncio.to_thread(git_host.status, "github", fresh)


@router.post("/github/sign-in")
async def sign_in(user=Depends(current_user)):
    """Begins GitHub's own sign-in. Answers with the short code to approve on GitHub, and where."""
    try:
        return await asyncio.to_thread(git_host.sign_in)
    except git_host.Refused as error:
        raise refused(error)


@router.post("/github/sign-out")
async def sign_out(user=Depends(current_user)):
    try:
        return await asyncio.to_thread(git_host.sign_out)
    except git_host.Refused as error:
        raise refused(error)


@router.get("/github/repositories")
async def repositories(user=Depends(current_user)):
    try:
        return await asyncio.to_thread(git_host.repositories)
    except git_host.Refused as error:
        raise refused(error)


@router.get("/projects/{project_id}/github")
async def where(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Where this project lives on GitHub, when it does."""
    project = project_for(session, project_id, user)

    return await asyncio.to_thread(git_host.where_it_is, project)


@router.post("/projects/{project_id}/github")
async def publish(project_id: uuid.UUID, body: Publish, session: Session = Depends(get_session), user=Depends(current_user)):
    """Puts the project on GitHub as a new repository, private unless asked otherwise."""
    project = project_for(session, project_id, user)

    try:
        return await asyncio.to_thread(git_host.publish, project, body.name, body.private)
    except git_host.Refused as error:
        raise refused(error)


@router.post("/github/clone", status_code=201)
async def clone(body: Clone, session: Session = Depends(get_session), user=Depends(current_user)):
    """Brings one of the owner's repositories down and opens it as a project."""
    try:
        into = folders.check(body.where)
        folder = await asyncio.to_thread(git_host.clone, body.repo, into)
    except (git_host.Refused, folders.Refused) as error:
        raise refused(error)

    project = projects.open_folder(session, owner_of(user), str(folder))

    return {"id": str(project.id), "name": project.name, "path": project.path}
