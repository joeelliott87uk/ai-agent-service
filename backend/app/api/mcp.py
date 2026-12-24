import asyncio
import html
import json
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import mcp, vault

router = APIRouter(prefix="/mcp")
CALLBACK = "/api/mcp/oauth/callback"  # where a service sends the owner's browser back to after they have signed in there
LOCAL = ("localhost", "127.0.0.1", "[::1]")


class Connection(BaseModel):
    command: str
    secrets: list[str] = []


class RemoteConnection(BaseModel):
    url: str = Field(max_length=500)
    name: str | None = Field(default=None, max_length=24)  # left out, it is named from its address
    secret: str | None = Field(default=None, max_length=80)  # the secret that holds its key, for a service connected with a pasted key
    key: str | None = Field(default=None, max_length=4000)  # the key itself, pasted by the owner. It is kept as a secret and never sent back


class Switch(BaseModel):
    enabled: bool


def owner_of(user):
    return user.id if user else None


def came_from(request):
    """The address of this app as the owner's browser knows it, which is where a service must send them back to. It is
    taken from the request itself, and only ever one this app is being used at: this computer, or the name it was
    asked for by."""
    origin = request.headers.get("origin") or ""
    parts = urlsplit(origin)

    if parts.scheme in ("http", "https") and parts.netloc and (parts.hostname in LOCAL or parts.hostname == "localhost" or parts.netloc == request.headers.get("host")):
        return f"{parts.scheme}://{parts.netloc}"

    return f"{request.url.scheme}://{request.headers.get('host') or request.url.netloc}"


@router.get("")
def list_servers(session: Session = Depends(get_session), user=Depends(current_user)):
    """The tool servers of whoever is signed in. The keys they use are named, never shown."""
    return mcp.saved(session, owner_of(user))


@router.get("/catalog")
def list_catalog(session: Session = Depends(get_session), user=Depends(current_user)):
    """Services that can be connected with one press, each with whether it is connected already."""
    return mcp.catalog(session, owner_of(user))


@router.post("/remote")
async def connect_remote(body: RemoteConnection, request: Request, session: Session = Depends(get_session), user=Depends(current_user)):
    """Saves a server by its address and connects it in the same go. Answers with what it offers, or with the address of
    the service's own sign-in page when the owner has to sign in there first."""
    owner = owner_of(user)

    try:
        row = mcp.save_remote(session, owner, body.url, body.name, body.secret)

        if body.key and body.key.strip():
            vault.save(session, owner, mcp.key_name(row.name), body.key)
            row = mcp.save_remote(session, owner, body.url, row.name, mcp.key_name(row.name))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    try:
        return {"name": row.name, **await asyncio.to_thread(mcp.connect, session, owner, row, f"{came_from(request)}{CALLBACK}")}
    except mcp.Refused as error:
        raise HTTPException(status_code=422, detail=f"The {row.name} server could not be connected: {error}.")


@router.get("/oauth/callback", response_class=HTMLResponse)
async def signed_in(state: str = "", code: str = "", error: str = "", session: Session = Depends(get_session)):
    """Where a service sends the owner back to. The word it carries proves which sign-in this is, so nothing else is
    asked of whoever arrives here. The page says how it went, tells the window that opened it, and closes."""
    try:
        if error or not code:
            raise mcp.Refused(f"the service said: {error}" if error else "the service sent nothing back")

        name = await asyncio.to_thread(mcp.signed_in, session, state, code)
        said, told = f"{name} is connected. You can close this window.", {"mcp": name, "connected": True}
    except mcp.Refused as problem:
        said, told = f"That did not work: {problem}.", {"mcp": None, "connected": False}

    return (
        '<!doctype html><meta charset="utf-8"><title>Tool server</title>'
        f'<body style="font-family: system-ui, sans-serif; padding: 2rem; color: #111"><p>{html.escape(said)}</p>'
        f"<script>try {{ window.opener && window.opener.postMessage({json.dumps(told)}, window.location.origin); }} catch (e) {{}} setTimeout(() => window.close(), 1500);</script>"
    )


@router.put("/{name}")
def set_server(name: str, body: Connection, session: Session = Depends(get_session), user=Depends(current_user)):
    try:
        mcp.save(session, owner_of(user), name, body.command, body.secrets)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    return mcp.saved(session, owner_of(user))


@router.put("/{name}/enabled")
def switch_server(name: str, body: Switch, session: Session = Depends(get_session), user=Depends(current_user)):
    """Offers a server's tools to agents, or keeps it connected and out of their way."""
    if not mcp.set_enabled(session, owner_of(user), name.lower(), body.enabled):
        raise HTTPException(status_code=404, detail="There is no server with that name.")

    return mcp.saved(session, owner_of(user))


@router.post("/{name}/check")
async def check_server(name: str, session: Session = Depends(get_session), user=Depends(current_user)):
    """Starts the server and lists what it offers, so the user knows it works before an agent needs it."""
    owner = owner_of(user)
    row = mcp.find(session, owner, name.lower())

    if row is None:
        raise HTTPException(status_code=404, detail="There is no server with that name.")

    try:
        return {"tools": await asyncio.to_thread(mcp.checked, session, owner, row)}
    except mcp.Refused as error:
        raise HTTPException(status_code=422, detail=f"The {row.name} server is not working: {error}.")


@router.delete("/{name}")
def delete_server(name: str, session: Session = Depends(get_session), user=Depends(current_user)):
    if not mcp.remove(session, owner_of(user), name.lower()):
        raise HTTPException(status_code=404, detail="There is no server with that name.")

    return mcp.saved(session, owner_of(user))
