import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import mcp

router = APIRouter(prefix="/mcp")


class Connection(BaseModel):
    command: str
    secrets: list[str] = []


@router.get("")
def list_servers(session: Session = Depends(get_session), user=Depends(current_user)):
    """The tool servers of whoever is signed in. The keys they use are named, never shown."""
    return mcp.saved(session, user.id if user else None)


@router.put("/{name}")
def set_server(name: str, body: Connection, session: Session = Depends(get_session), user=Depends(current_user)):
    try:
        mcp.save(session, user.id if user else None, name, body.command, body.secrets)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    return mcp.saved(session, user.id if user else None)


@router.post("/{name}/check")
async def check_server(name: str, session: Session = Depends(get_session), user=Depends(current_user)):
    """Starts the server and lists what it offers, so the user knows it works before an agent needs it."""
    owner = user.id if user else None
    row = mcp.find(session, owner, name.lower())

    if row is None:
        raise HTTPException(status_code=404, detail="There is no server with that name.")

    try:
        return {"tools": await asyncio.to_thread(mcp.checked, session, owner, row)}
    except mcp.Refused as error:
        raise HTTPException(status_code=422, detail=f"The {row.name} server is not working: {error}.")


@router.delete("/{name}")
def delete_server(name: str, session: Session = Depends(get_session), user=Depends(current_user)):
    if not mcp.remove(session, user.id if user else None, name.lower()):
        raise HTTPException(status_code=404, detail="There is no server with that name.")

    return mcp.saved(session, user.id if user else None)
