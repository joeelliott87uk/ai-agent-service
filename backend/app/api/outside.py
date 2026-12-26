"""Outside coding tools in the Code window, as the page and the tools themselves reach them.

The page's routes are the owner's, guarded like the terminals. The two routes a tool calls carry no sign-in: a tool is a
program on this computer, not a browser. They are opened by a long random word made for one sitting, which only that
sitting's tool was given, and they answer only a caller on this computer."""
import json
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import owner_of, project_for
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.providers import registry
from app.runtime import outside, terminals

LOG = logging.getLogger("uvicorn.error")
router = APIRouter()
LOCAL = {"127.0.0.1", "::1", "localhost"}
MOST_BYTES = 2_000_000


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1, max_length=80)
    cols: int = Field(default=80, ge=2, le=terminals.MOST_COLS)
    rows: int = Field(default=24, ge=2, le=terminals.MOST_ROWS)


def own_address(request):
    """Where this server itself listens, which is where a tool on this computer reaches it."""
    port = (request.scope.get("server") or (None, 8000))[1] or 8000

    return f"http://127.0.0.1:{port}"


@router.get("/projects/{project_id}/outside", dependencies=[Depends(from_this_app)])
async def list_outside(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The tools that can be run here and the sittings running now, each with what it is waiting on the owner for."""
    project = project_for(session, project_id, user)

    return {"tools": outside.shown_tools(session, owner_of(user)), "sittings": outside.listing(session, project)}


@router.post("/projects/{project_id}/outside", status_code=201, dependencies=[Depends(from_this_app)])
async def start_outside(project_id: uuid.UUID, body: StartRequest, request: Request, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    try:
        row, terminal = outside.start(session, project, body.tool, own_address(request), body.cols, body.rows, owner_of(user))
    except outside.Refused as error:
        raise HTTPException(status_code=422, detail=str(error))

    return {"id": str(row.id), "terminal": terminal.shown()}


class Added(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    line: str = Field(min_length=1, max_length=2000)  # the whole command that starts it. {mcp_url} in it is put in as this app's tool server


class Choices(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paths: dict[str, str] = Field(default_factory=dict)  # where a tool is, for one that was not found by itself
    added: list[Added] = Field(default_factory=list, max_length=outside.MOST_ADDED)
    models: dict[str, list[str]] | None = None  # for each tool, the models of its maker's to choose between. Left out, they stay as they are


@router.put("/settings/coding-tools", dependencies=[Depends(from_this_app)])
async def choose_tools(body: Choices, session: Session = Depends(get_session), user=Depends(current_user)):
    """Saves where the owner's tools are and the tools they added, and answers with every tool as it now stands."""
    outside.choose(session, owner_of(user), body.paths, [item.model_dump() for item in body.added], body.models)
    registry.forget_models("own-tools")  # the list of models an agent can be given is read again, with these in it

    return {"tools": outside.shown_tools(session, owner_of(user)), **outside.chosen(session, owner_of(user))}


@router.get("/settings/coding-tools", dependencies=[Depends(from_this_app)])
async def chosen_tools(session: Session = Depends(get_session), user=Depends(current_user)):
    return {"tools": outside.shown_tools(session, owner_of(user)), **outside.chosen(session, owner_of(user))}


@router.post("/projects/{project_id}/outside/install", status_code=201, dependencies=[Depends(from_this_app)])
async def install_outside(project_id: uuid.UUID, body: StartRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs a tool's install command in a terminal in the project."""
    project = project_for(session, project_id, user)

    try:
        return {"terminal": outside.install(session, project, body.tool, owner_of(user), body.cols, body.rows).shown()}
    except outside.Refused as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.post("/projects/{project_id}/outside/sign-in", status_code=201, dependencies=[Depends(from_this_app)])
async def sign_in_outside(project_id: uuid.UUID, body: StartRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs a tool's own sign-in in a terminal in the project."""
    project = project_for(session, project_id, user)

    try:
        return {"terminal": outside.sign_in(session, project, body.tool, owner_of(user), body.cols, body.rows).shown()}
    except outside.Refused as error:
        raise HTTPException(status_code=422, detail=str(error))


def sitting_for(request, token):
    sitting = outside.by_token.get(token)
    outside.BASE["address"] = own_address(request)

    if sitting is None or (request.client and request.client.host not in LOCAL):
        # Written down, since the tool that was turned away then works without its tools and says only that they are gone
        LOG.warning("A tool asked this app for its tools and was turned away: %s", "its key is not one in use" if sitting is None else "it did not ask from this computer")

        raise HTTPException(status_code=404, detail="Not found")

    return sitting


async def sent(request):
    body = await request.body()

    if len(body) > MOST_BYTES:
        raise HTTPException(status_code=413, detail="Too much was sent")

    try:
        return json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="That is not JSON")


@router.post("/outside/{token}/before")
async def before(token: str, request: Request):
    """Asked by a tool before it changes a file: whether it may."""
    sitting = sitting_for(request, token)
    step = await sent(request)

    if not isinstance(sitting, outside.Sitting):
        raise HTTPException(status_code=404, detail="Not found")

    return outside.before(sitting, step if isinstance(step, dict) else {})


@router.post("/outside/{token}/mcp")
async def tool_server(token: str, request: Request):
    """This app's own tool server, for one sitting."""
    sitting = sitting_for(request, token)
    message = await sent(request)

    # A tool in a terminal and a tool behind an agent are both answered here, each by what it was given
    answer = sitting.answer if hasattr(sitting, "answer") else (lambda item: outside.answer(sitting, item))

    if isinstance(message, list):
        answers = [found for item in message if isinstance(item, dict) and (found := await answer(item)) is not None]

        return JSONResponse(answers) if answers else Response(status_code=202)

    if not isinstance(message, dict):
        raise HTTPException(status_code=400, detail="That is not a message")

    found = await answer(message)

    return JSONResponse(found) if found is not None else Response(status_code=202)


@router.get("/outside/{token}/mcp")
async def no_stream(token: str, request: Request):
    """A tool may ask to be sent things unasked. This server never has any, and says so the way the protocol allows."""
    sitting_for(request, token)

    return Response(status_code=405)
