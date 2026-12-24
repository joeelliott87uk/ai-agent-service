"""The owner's terminals in Code, as the page reaches them. What a terminal prints is sent to the page over one
connection that stays open, the same way an agent's activity is. What is typed is posted back."""
import asyncio
import base64
import json
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import project_for
from app.api.stream import leaving
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import terminals

LOOK_SECONDS = 0.02  # how often a stream looks for something new to send. Looking is one read of memory
BEAT_SECONDS = 15  # with nothing printed, often enough that nothing between here and the page closes a quiet connection


def from_this_app(request: Request):
    """A terminal runs whatever it is sent, so it is only ever reached from this app's own pages. A browser says which
    site a request comes from, and one from any other site is turned away, whoever is signed in."""
    origin = request.headers.get("origin")

    if origin and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(status_code=403, detail="Terminals can only be used from this app.")


router = APIRouter(dependencies=[Depends(from_this_app)])


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shell: str | None = Field(default=None, max_length=200)
    cols: int = Field(default=80, ge=2, le=terminals.MOST_COLS)
    rows: int = Field(default=24, ge=2, le=terminals.MOST_ROWS)


class InputRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data: str = Field(min_length=1, max_length=terminals.MOST_INPUT)


class SizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cols: int = Field(ge=2, le=terminals.MOST_COLS)
    rows: int = Field(ge=2, le=terminals.MOST_ROWS)


def terminal_for(session, project_id, terminal_id, user):
    project = project_for(session, project_id, user)  # only the project's owner gets as far as its terminals

    try:
        return terminals.find(project.id, terminal_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Terminal not found")


@router.get("/projects/{project_id}/terminals")
def list_terminals(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The terminals running in the project, and the shells a new one can be started with."""
    project = project_for(session, project_id, user)

    terminals.restore(project)  # the ones that were open when the server last stopped, put back the first time they are asked for

    return {"terminals": [terminal.shown() for terminal in terminals.of(project.id)], "shells": list(terminals.shells())}


@router.post("/projects/{project_id}/terminals", status_code=201)
def start_terminal(project_id: uuid.UUID, body: StartRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    try:
        return terminals.start(project_for(session, project_id, user), body.shell, body.cols, body.rows).shown()
    except terminals.Refused as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.delete("/projects/{project_id}/terminals/{terminal_id}", status_code=204)
def close_terminal(project_id: uuid.UUID, terminal_id: str, session: Session = Depends(get_session), user=Depends(current_user)):
    terminals.close(terminal_for(session, project_id, terminal_id, user))


@router.post("/projects/{project_id}/terminals/{terminal_id}/input", status_code=204)
def type_into(project_id: uuid.UUID, terminal_id: str, body: InputRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    terminal = terminal_for(session, project_id, terminal_id, user)

    try:
        terminal.shell.write(body.data.encode("utf-8"))
    except Exception:
        raise HTTPException(status_code=410, detail="That terminal has ended.")


@router.post("/projects/{project_id}/terminals/{terminal_id}/size", status_code=204)
def resize(project_id: uuid.UUID, terminal_id: str, body: SizeRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    terminal = terminal_for(session, project_id, terminal_id, user)

    try:
        terminal.shell.resize(body.cols, body.rows)
    except Exception:
        pass  # it ended a moment ago, and the page is about to be told so


async def follow(terminal, after, gone, look=LOOK_SECONDS):
    """Yields what the terminal prints as it prints it, starting after the first `after` bytes. Each message says how far
    it goes, so a page that lost the connection asks again from there and misses nothing. What a page was already sent
    before this one joined is marked old. The last message says the shell ended. gone is asked before each look and ends the stream once the page has left."""
    quiet = 0.0
    shown_before = terminal.shown_upto  # up to here a page has had it already, and answered whatever the shell asked in it

    while not leaving.is_set() and not await gone():
        data, upto = terminal.since(after)

        if data:
            start = upto - len(data)

            if start < shown_before < upto:  # stop where the old part ends, so a message is all old or all new
                data, upto = data[:shown_before - start], shown_before

            # Old output is marked, so the page draws it and does not answer it. A shell asks its terminal questions as
            # it starts, and an answer given again on every reload would land in the shell as typed text
            old = {"old": True} if upto <= shown_before else {}
            terminal.shown_upto = max(terminal.shown_upto, upto)

            yield f"data: {json.dumps({'at': upto, 'data': base64.b64encode(data).decode(), **old})}\n\n"
            after, quiet = upto, 0.0
            continue  # there may be more straight away

        if terminal.ended:
            yield f"data: {json.dumps({'ended': True, 'code': terminal.code})}\n\n"
            return

        quiet += look

        if quiet >= BEAT_SECONDS:
            yield ": still here\n\n"
            quiet = 0.0

        await asyncio.sleep(look)


# Async on purpose: it waits between looks without holding a thread for as long as the terminal is open
@router.get("/projects/{project_id}/terminals/{terminal_id}/stream")
async def stream(project_id: uuid.UUID, terminal_id: str, request: Request, after: int = 0, session: Session = Depends(get_session), user=Depends(current_user)):
    terminal = terminal_for(session, project_id, terminal_id, user)

    return StreamingResponse(
        follow(terminal, max(after, 0), request.is_disconnected), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},  # nothing on the way may hold messages back to send them together
    )
