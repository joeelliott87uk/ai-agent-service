import asyncio
import logging

from app.api.chat import ChatRequest, chat
from app.persistence import database
from app.persistence.models import Conversation
from app.runtime import checkpoints
from app.runtime.jobs import jobs

LOG = logging.getLogger("uvicorn.error")

FIRST_CHECK_SECONDS = 10  # after the server starts, so a run cut off by a power cut carries on soon
CHECK_SECONDS = 30


def start_in_background(request):
    async def work():
        with database.SessionLocal() as own:
            return await chat(request, own)

    return work


async def resume_due(open_session):
    """Carries on every paused run whose time has come. Returns the ids of the ones it started."""
    started = []

    with open_session() as session:
        for record in checkpoints.due_for_resume(session):
            if jobs.running(record.agent_id):
                continue

            kept = record.conversation_id if record.conversation_id and session.get(Conversation, record.conversation_id) else None
            request = ChatRequest(message=record.goal, agent_id=record.agent_id, conversation_id=kept, resume_run=record.id)

            checkpoints.note_auto_resume(session, record)
            jobs.start(record.agent_id, record.goal, str(kept) if kept else None, start_in_background(request))
            LOG.info("Carrying on a run that stopped (%s): %s", record.reason, record.goal[:60])
            started.append(record.id)

    return started


async def auto_resume_loop(open_session=None):
    """Looks every so often for runs that should carry on without waiting for a person."""
    open_session = open_session or (lambda: database.SessionLocal())

    await asyncio.sleep(FIRST_CHECK_SECONDS)

    while True:
        try:
            await resume_due(open_session)
        except Exception:
            LOG.exception("Could not check for runs to carry on")

        await asyncio.sleep(CHECK_SECONDS)