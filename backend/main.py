import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.agents import router as agents_router
from app.api.approvals import router as approvals_router
from app.api.chat import router as chat_router
from app.api.conversations import router as conversations_router
from app.api.headshots import router as headshots_router
from app.api.health import router as health_router
from app.api.models import router as models_router
from app.api.notes import router as notes_router
from app.api.permissions import router as permissions_router
from app.api.runs import router as runs_router
from app.api.tools import router as tools_router
from app.media.cleanup import remove_orphan_headshots
from app.media.headshots import MEDIA_DIR
from app.persistence.database import SessionLocal, init_db
from app.providers.registry import load_models


@asynccontextmanager
async def lifespan(app):
    init_db()

    with SessionLocal() as session:
        removed = remove_orphan_headshots(session)

    if removed:
        print(f"Removed {removed} orphaned headshot file(s).")

    warm = asyncio.create_task(load_models())

    yield

    warm.cancel()


app = FastAPI(title="AI Agent Service", version="0.1.0", lifespan=lifespan)
app.include_router(agents_router)
app.include_router(approvals_router)
app.include_router(chat_router)
app.include_router(conversations_router)
app.include_router(headshots_router)
app.include_router(health_router)
app.include_router(models_router)
app.include_router(notes_router)
app.include_router(permissions_router)
app.include_router(runs_router)
app.include_router(tools_router)
app.mount("/media", StaticFiles(directory=MEDIA_DIR), name="media")