"""Git for a project and searching it, as the Code page reaches them."""
import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import project_for
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import git_panel
from app.runtime.git_host import Refused

router = APIRouter(dependencies=[Depends(from_this_app)])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Paths(Strict):
    paths: list[str] = Field(min_length=1, max_length=2000)


class Message(Strict):
    message: str = Field(min_length=1, max_length=5000)


class Branch(Strict):
    name: str = Field(min_length=1, max_length=120)
    new: bool = False


class Settle(Strict):
    path: str = Field(min_length=1, max_length=1000)
    take: str = Field(pattern="^(mine|theirs|as it is)$")


class PullRequest(Strict):
    title: str = Field(min_length=1, max_length=300)
    body: str = Field(default="", max_length=20000)


class Search(Strict):
    query: str = Field(min_length=1, max_length=1000)
    regex: bool = False
    case: bool = False
    word: bool = False
    only: str = Field(default="", max_length=500)  # which files, as patterns with commas between: *.py, src/*


class Replace(Search):
    new: str = Field(max_length=5000)
    paths: list[str] | None = Field(default=None, max_length=5000)  # only these files, of the ones it was found in


async def done(work, *given):
    try:
        return await asyncio.to_thread(work, *given)
    except Refused as error:
        raise HTTPException(status_code=422, detail=str(error))


def of(project_id, session, user):
    return project_for(session, project_id, user)


@router.get("/projects/{project_id}/git")
async def read(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.state, of(project_id, session, user))


@router.get("/projects/{project_id}/git/diff")
async def diff(project_id: uuid.UUID, path: str, staged: bool = False, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.diff, of(project_id, session, user), path, staged)


@router.post("/projects/{project_id}/git/stage")
async def stage(project_id: uuid.UUID, body: Paths, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.stage, of(project_id, session, user), body.paths)


@router.post("/projects/{project_id}/git/unstage")
async def unstage(project_id: uuid.UUID, body: Paths, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.unstage, of(project_id, session, user), body.paths)


@router.post("/projects/{project_id}/git/discard")
async def discard(project_id: uuid.UUID, body: Paths, session: Session = Depends(get_session), user=Depends(current_user)):
    """Throws away changes. The page asks the owner first: git cannot bring them back."""
    return await done(git_panel.discard, of(project_id, session, user), body.paths)


@router.post("/projects/{project_id}/git/commit")
async def commit(project_id: uuid.UUID, body: Message, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.commit, of(project_id, session, user), body.message)


@router.post("/projects/{project_id}/git/{what}")
async def act(project_id: uuid.UUID, what: str, session: Session = Depends(get_session), user=Depends(current_user)):
    """Send, fetch, both, or finish or give up a merge."""
    work = {"push": git_panel.push, "pull": git_panel.pull, "sync": git_panel.sync, "finish-merge": git_panel.finish_merge, "abandon-merge": git_panel.abandon_merge}.get(what)

    if work is None:
        raise HTTPException(status_code=404, detail="Not found")

    return await done(work, of(project_id, session, user))


@router.get("/projects/{project_id}/git/branches")
async def branches(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.branches, of(project_id, session, user))


@router.put("/projects/{project_id}/git/branch")
async def switch(project_id: uuid.UUID, body: Branch, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.switch, of(project_id, session, user), body.name, body.new)


@router.put("/projects/{project_id}/git/merge")
async def merge(project_id: uuid.UUID, body: Branch, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.merge, of(project_id, session, user), body.name)


@router.put("/projects/{project_id}/git/conflict")
async def settle(project_id: uuid.UUID, body: Settle, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.settle, of(project_id, session, user), body.path, body.take)


@router.get("/projects/{project_id}/git/history")
async def history(project_id: uuid.UUID, path: str | None = None, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.history, of(project_id, session, user), path)


@router.get("/projects/{project_id}/git/history/{commit_id}")
async def commit_files(project_id: uuid.UUID, commit_id: str, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.commit_files, of(project_id, session, user), commit_id)


@router.get("/projects/{project_id}/pull-requests")
async def pull_requests(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.pull_requests, of(project_id, session, user))


@router.post("/projects/{project_id}/pull-requests", status_code=201)
async def open_pull_request(project_id: uuid.UUID, body: PullRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.open_pull_request, of(project_id, session, user), body.title, body.body)


@router.post("/projects/{project_id}/pull-requests/{number}/merge")
async def merge_pull_request(project_id: uuid.UUID, number: int, session: Session = Depends(get_session), user=Depends(current_user)):
    """Merges a pull request. Only ever from the owner pressing Merge on the page."""
    return await done(git_panel.merge_pull_request, of(project_id, session, user), number)


@router.post("/projects/{project_id}/search")
async def search(project_id: uuid.UUID, body: Search, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.search, of(project_id, session, user), body.query, body.regex, body.case, body.word, body.only)


@router.post("/projects/{project_id}/replace")
async def replace(project_id: uuid.UUID, body: Replace, session: Session = Depends(get_session), user=Depends(current_user)):
    return await done(git_panel.replace, of(project_id, session, user), body.query, body.new, body.regex, body.case, body.word, body.only, body.paths)
