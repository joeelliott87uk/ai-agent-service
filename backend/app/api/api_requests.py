"""Trying a project's API, as the Code window reaches it. A request is sent from this server to wherever it says, with
the owner's keys in it, so only this app's own pages get here."""
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import project_for
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import api_requests
from app.runtime.servers import Refused

router = APIRouter(dependencies=[Depends(from_this_app)])


class Saved(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=300)  # the request: its name, or its collection and its name
    request: dict[str, Any]  # tidied before it is kept: only what a request has stays


class Named(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=300)


class Sent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request: dict[str, Any]  # as it is on the page, saved or not
    environment: str | None = Field(default=None, max_length=100)


class Value(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(max_length=20000)  # *** for a private one means the one already kept
    private: bool = False  # kept in the file git leaves out


class Environments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environments: dict[str, dict[str, Value]] = Field(max_length=30)  # every environment, whole


class RunAll(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection: str | None = Field(default=None, max_length=300)  # only this collection. Left out, every saved request
    environment: str | None = Field(default=None, max_length=100)


class Imported(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=api_requests.MOST_IMPORT)  # what the file holds


def done(work):
    try:
        return work()
    except LookupError:
        raise HTTPException(status_code=404, detail="Request not found")
    except Refused as error:
        raise HTTPException(status_code=422, detail=str(error))
    except OSError as error:
        raise HTTPException(status_code=422, detail=f"The file could not be written: {error.strerror or error}")


@router.get("/projects/{project_id}/requests")
def list_requests(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    return api_requests.listing(project_for(session, project_id, user))


@router.post("/projects/{project_id}/requests/read")
def read_request(project_id: uuid.UUID, body: Named, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    return done(lambda: api_requests.read(project, body.path))


@router.put("/projects/{project_id}/requests")
def save_request(project_id: uuid.UUID, body: Saved, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    done(lambda: api_requests.save(project, body.path, body.request))

    return api_requests.listing(project)


@router.post("/projects/{project_id}/requests/remove")
def remove_request(project_id: uuid.UUID, body: Named, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    done(lambda: api_requests.remove(project, body.path))

    return api_requests.listing(project)


@router.put("/projects/{project_id}/requests/environments")
def set_environments(project_id: uuid.UUID, body: Environments, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    done(lambda: api_requests.set_environments(project, {name: {key: value.model_dump() for key, value in values.items()} for name, values in body.environments.items()}))

    return api_requests.listing(project)


@router.post("/projects/{project_id}/requests/send")
def send_request(project_id: uuid.UUID, body: Sent, session: Session = Depends(get_session), user=Depends(current_user)):
    """Sends a request and answers with what came back and how each of its checks went."""
    project = project_for(session, project_id, user)

    return done(lambda: api_requests.send(project, body.request, body.environment))


@router.get("/projects/{project_id}/requests/routes")
def list_routes(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The routes of the project's running servers that describe themselves, each as a request ready to send."""
    return api_requests.routes(project_for(session, project_id, user))


@router.post("/projects/{project_id}/requests/run")
def run_requests(project_id: uuid.UUID, body: RunAll, session: Session = Depends(get_session), user=Depends(current_user)):
    """Sends every saved request, or one collection of them, and answers with how each went."""
    project = project_for(session, project_id, user)

    return done(lambda: api_requests.run_all(project, body.collection, body.environment))


@router.post("/projects/{project_id}/requests/import")
def import_requests(project_id: uuid.UUID, body: Imported, session: Session = Depends(get_session), user=Depends(current_user)):
    """Brings a Postman collection in as request files."""
    project = project_for(session, project_id, user)
    made = done(lambda: api_requests.import_postman(project, body.text))

    return {"made": made, **api_requests.listing(project)}
