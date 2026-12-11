import os
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.auth.deps import current_user
from app.auth.owners import agent_for
from app.persistence.database import get_session
from app.runtime.folders import working_folder
from app.tools.workspace_tools import SKIP_DIRS, inside

router = APIRouter()

MAX_LISTED = 500
MAX_ZIP_BYTES = 500_000_000


def workspace_of(session, agent_id, user=None):
    agent_for(session, agent_id, user)

    return working_folder(session, agent_id)  # the trusted folder in use, or the agent's own workspace


def resolve(workspace, path):
    try:
        return inside(workspace, path)
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error))


def zip_folder(folder):
    """A zip of a folder, written to a temporary file. Bulky folders such as node_modules are left out."""
    handle, name = tempfile.mkstemp(suffix=".zip")
    os.close(handle)
    total = 0

    try:
        with zipfile.ZipFile(name, "w", zipfile.ZIP_DEFLATED) as archive:
            for root, dirs, files in os.walk(folder):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]

                for file in files:
                    path = Path(root, file)

                    if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
                        continue

                    total += path.stat().st_size

                    if total > MAX_ZIP_BYTES:
                        raise HTTPException(status_code=413, detail="That folder is too big to download in one go. Download parts of it.")

                    archive.write(path, path.relative_to(folder).as_posix())
    except BaseException:
        os.unlink(name)
        raise

    return name


@router.get("/agents/{agent_id}/files")
def list_agent_files(agent_id: uuid.UUID, path: str = "", session: Session = Depends(get_session), user=Depends(current_user)):
    """The files an agent has made, so they can be found. A folder is listed one level at a time."""
    workspace = workspace_of(session, agent_id, user)
    folder = resolve(workspace, path)

    if not folder.exists() and not path:
        return {"path": "", "entries": []}

    if not folder.is_dir():
        raise HTTPException(status_code=404, detail="That is not a folder in the agent's workspace.")

    entries = []

    for item in sorted(folder.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))[:MAX_LISTED]:
        info = item.stat()
        entries.append({
            "name": item.name,
            "path": item.relative_to(workspace.resolve()).as_posix(),
            "kind": "folder" if item.is_dir() else "file",
            "size": None if item.is_dir() else info.st_size,
            "modified": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
        })

    return {"path": path, "entries": entries}


@router.get("/agents/{agent_id}/files/download")
def download_agent_file(agent_id: uuid.UUID, path: str, session: Session = Depends(get_session), user=Depends(current_user)):
    """Downloads a file from an agent's workspace, or a folder as a zip. It is always sent as a download and never shown
    in the page, so a web page the agent wrote cannot run inside the app."""
    workspace = workspace_of(session, agent_id, user)
    target = resolve(workspace, path)

    if not path.strip() or not target.exists():
        raise HTTPException(status_code=404, detail="File not found")

    headers = {"X-Content-Type-Options": "nosniff"}

    if target.is_dir():
        name = zip_folder(target)

        return FileResponse(
            name, media_type="application/zip", filename=f"{target.name}.zip", headers=headers,
            content_disposition_type="attachment", background=BackgroundTask(os.unlink, name),
        )

    return FileResponse(target, filename=target.name, headers=headers, content_disposition_type="attachment")
