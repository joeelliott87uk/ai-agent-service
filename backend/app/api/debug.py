"""The debugger, as the Code window reaches it. It runs the owner's code and works out expressions inside it, so only
this app's own pages get here."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import project_for
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import debug
from app.runtime.servers import Refused

router = APIRouter(dependencies=[Depends(from_this_app)])


class Breakpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line: int = Field(ge=1, le=10_000_000)
    condition: str | None = Field(default=None, max_length=1000)  # stop only when this is true there


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str | None = Field(default=None, max_length=1000)  # a file in the project to run
    server: str | None = Field(default=None, max_length=300)  # or one of the project's servers, by its key
    tests: str | None = Field(default=None, max_length=200)  # or one test: the set it is in
    test: str | None = Field(default=None, max_length=2000)  # and its id
    breakpoints: dict[str, list[Breakpoint]] = Field(default={}, max_length=500)  # by file, as a path in the project
    on_error: str = Field(default="uncaught", pattern="^(uncaught|all|none)$")  # which errors it stops on


class DoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    what: str = Field(pattern="^(continue|over|into|out|pause|stop)$")


class BreakpointsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)
    breakpoints: list[Breakpoint] = Field(max_length=500)  # every one in that file


class EvaluateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expression: str = Field(min_length=1, max_length=4000)
    frame: int | None = None  # the call it is worked out in
    watch: bool = False  # for a value that is watched, not something typed into the console


def done(work):
    try:
        return work()
    except LookupError:
        raise HTTPException(status_code=404, detail="Not found")
    except (Refused, debug.DebugError) as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.get("/projects/{project_id}/debug")
def debug_state(project_id: uuid.UUID, since: int = 0, session: Session = Depends(get_session), user=Depends(current_user)):
    """What is being debugged: whether it is running or stopped, where, and what it has printed since the place given."""
    return debug.state(project_for(session, project_id, user), max(0, since))


@router.post("/projects/{project_id}/debug/start")
def start_debugging(project_id: uuid.UUID, body: StartRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)
    points = {path: [point.model_dump() for point in points] for path, points in body.breakpoints.items()}

    if body.tests and body.test:
        done(lambda: debug.start_test(project, body.tests, body.test, points, body.on_error))
    elif body.server:
        done(lambda: debug.start_server(project, body.server, points, body.on_error))
    elif body.file:
        done(lambda: debug.start_file(project, body.file, points, body.on_error))
    else:
        raise HTTPException(status_code=422, detail="Say which file or test to debug.")

    return debug.state(project)


@router.post("/projects/{project_id}/debug/do")
def debug_do(project_id: uuid.UUID, body: DoRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Carries on, steps, pauses or stops what is being debugged."""
    project = project_for(session, project_id, user)

    done(lambda: debug.need(project).do(body.what))

    return debug.state(project)


@router.post("/projects/{project_id}/debug/breakpoints")
def set_breakpoints(project_id: uuid.UUID, body: BreakpointsRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Tells a program that is being debugged the breakpoints of one file, as they now are."""
    project = project_for(session, project_id, user)

    done(lambda: debug.need(project).set_breakpoints(body.path.replace("\\", "/"), [point.model_dump() for point in body.breakpoints]))

    return debug.state(project)


@router.get("/projects/{project_id}/debug/scopes")
def debug_scopes(project_id: uuid.UUID, frame: int, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    return done(lambda: debug.need(project).scopes(frame))


@router.get("/projects/{project_id}/debug/variables")
def debug_variables(project_id: uuid.UUID, ref: int, frame: int | None = None, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    return done(lambda: debug.need(project).variables(ref, frame))


@router.post("/projects/{project_id}/debug/evaluate")
def debug_evaluate(project_id: uuid.UUID, body: EvaluateRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Works out an expression where the program is stopped. It runs inside the owner's program."""
    project = project_for(session, project_id, user)

    return done(lambda: debug.need(project).evaluate(body.expression, body.frame, "watch" if body.watch else "repl"))
