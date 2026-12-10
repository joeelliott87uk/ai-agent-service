from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.media.headshots import MEDIA_DIR

router = APIRouter()


@router.get("/media/{path:path}")
def media(path: str):
    """Headshots and the images in chats. These used to be served as plain static files, which anyone could open without signing in."""
    root = MEDIA_DIR.resolve()
    found = (root / path).resolve()

    if not found.is_relative_to(root) or not found.is_file():
        raise HTTPException(status_code=404, detail="Not found")

    return FileResponse(found, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"})