import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.projects import project_for, refused
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import changes, code_notes

router = APIRouter(dependencies=[Depends(from_this_app)])  # these put files back, so they are only ever reached from this app's own pages


class PathsRequest(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=500)  # inside the project, with forward slashes


class BlockRequest(BaseModel):
    path: str
    seen: str  # what the file held when the block was shown, as the answer that showed it named it
    was: tuple[int, int]  # the block's lines before the job: first and last, with last 0 when the job added it
    now: tuple[int, int]  # and its lines now, with last 0 when the job removed it


def job_for(session, project, run_id):
    try:
        return changes.find(session, project, run_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Job not found")


@router.get("/projects/{project_id}/jobs")
def list_jobs(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The jobs agents have done in the project, newest first, each with the files it changed and how many still wait for the owner."""
    return changes.listing(session, project_for(session, project_id, user))


@router.get("/projects/{project_id}/jobs/{run_id}/file")
def read_changed_file(project_id: uuid.UUID, run_id: uuid.UUID, path: str, session: Session = Depends(get_session), user=Depends(current_user)):
    """One file a job changed, as it was before the job and as it is now."""
    project = project_for(session, project_id, user)

    try:
        return changes.file(project, job_for(session, project, run_id), path)
    except changes.Refused as error:
        raise refused(error)


@router.post("/projects/{project_id}/jobs/{run_id}/accept")
def accept_files(project_id: uuid.UUID, run_id: uuid.UUID, body: PathsRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)
    record = job_for(session, project, run_id)

    try:
        changes.accept(session, project, record, body.paths)
    except changes.Refused as error:
        raise refused(error)

    return changes.shown(session, project, record)


@router.post("/projects/{project_id}/jobs/{run_id}/reject")
def reject_files(project_id: uuid.UUID, run_id: uuid.UUID, body: PathsRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Puts the named files back as they were before the job. The present is saved first, so it can be undone."""
    project = project_for(session, project_id, user)
    record = job_for(session, project, run_id)

    try:
        done = changes.put_back(session, project, record, body.paths)
    except (changes.Refused, ValueError, RuntimeError) as error:
        raise refused(error)

    return {"done": done, "job": changes.shown(session, project, record)}


@router.post("/projects/{project_id}/jobs/{run_id}/undo")
def undo_job(project_id: uuid.UUID, run_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Puts every file the job touched back as it was before the job started."""
    project = project_for(session, project_id, user)
    record = job_for(session, project, run_id)

    try:
        done = changes.put_back(session, project, record)
    except (changes.Refused, ValueError, RuntimeError) as error:
        raise refused(error)

    return {"done": done, "job": changes.shown(session, project, record)}


@router.post("/projects/{project_id}/jobs/{run_id}/reject-block")
def reject_block(project_id: uuid.UUID, run_id: uuid.UUID, body: BlockRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Puts one block of a changed file back as it was before the job, and leaves the rest of the file alone."""
    project = project_for(session, project_id, user)
    record = job_for(session, project, run_id)

    try:
        changes.put_back_block(session, project, record, body.path, body.seen, body.was, body.now)
    except (changes.Refused, ValueError, UnicodeDecodeError, OSError) as error:
        raise refused(error)

    return changes.shown(session, project, record)


@router.get("/projects/{project_id}/jobs/{run_id}/steps")
def list_steps(project_id: uuid.UUID, run_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Every step of a job: what it used, what it was given and what came back."""
    project = project_for(session, project_id, user)

    return changes.steps(session, job_for(session, project, run_id))


@router.get("/projects/{project_id}/marks")
def read_marks(project_id: uuid.UUID, path: str, session: Session = Depends(get_session), user=Depends(current_user)):
    """The lines of a file an agent changed that still wait for the owner, for the editor to mark. Null when there are none."""
    return changes.marks(session, project_for(session, project_id, user), path)


@router.get("/projects/{project_id}/comments")
def list_comments(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The comments agents left on the project's code that are not resolved yet."""
    return code_notes.comments(session, project_for(session, project_id, user))


@router.post("/projects/{project_id}/comments/{comment_id}/resolve", status_code=204)
def resolve_comment(project_id: uuid.UUID, comment_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    try:
        code_notes.settle(session, project_for(session, project_id, user), comment_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Comment not found")
