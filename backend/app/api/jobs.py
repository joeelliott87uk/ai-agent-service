import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.chat import ChatRequest, chat
from app.auth.deps import current_user
from app.auth.owners import agent_for, guard, run_for, workflow_for
from app.persistence import database
from app.persistence.database import get_session
from app.persistence.models import Conversation
from app.runtime.checkpoints import RESUMABLE
from app.runtime.jobs import jobs

router = APIRouter()


def new_session():
    return database.SessionLocal()


@router.post("/chat/start", status_code=202)
async def start_chat(request: ChatRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Starts a chat that keeps running even if the page that asked for it goes away. Its result is read from the job."""
    if not request.agent_id:
        raise HTTPException(status_code=422, detail="background chats need an agent")

    if request.history:
        raise HTTPException(status_code=422, detail="history is only for chats without an agent")

    agent_for(session, request.agent_id, user)

    if request.workflow_id:
        workflow_for(session, request.workflow_id, user)

    if jobs.running(request.agent_id):
        raise HTTPException(status_code=409, detail="This agent is already working on something. Stop it or wait for it to finish.")

    async def work():
        with new_session() as own:
            return await chat(request, own)

    job = jobs.start(request.agent_id, request.message, str(request.conversation_id) if request.conversation_id else None, work)

    return {"job_id": job.id}


@router.post("/runs/{run_id}/resume", status_code=202)
async def resume_run(run_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Carries on a paused run in the background, from its last saved step."""
    record = run_for(session, run_id, user)

    if record.status not in RESUMABLE:
        raise HTTPException(status_code=409, detail="That run is not paused, so there is nothing to resume.")

    if jobs.running(record.agent_id):
        raise HTTPException(status_code=409, detail="This agent is already working on something. Stop it or wait for it to finish.")

    kept = record.conversation_id if record.conversation_id and session.get(Conversation, record.conversation_id) else None
    request = ChatRequest(message=record.goal, agent_id=record.agent_id, conversation_id=kept, resume_run=record.id)

    async def work():
        with new_session() as own:
            return await chat(request, own)

    job = jobs.start(record.agent_id, record.goal, str(kept) if kept else None, work)

    return {"job_id": job.id}


@router.get("/agents/{agent_id}/job")
async def current_job(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    guard(session, agent_id, user)

    return jobs.snapshot(agent_id)