import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers.registry import get_provider
from app.runtime.agents import run_agent

router = APIRouter()


class ChatRequest(BaseModel):
    message: str
    history: list[dict] = []
    agent_id: uuid.UUID | None = None


@router.post("/chat")
async def chat(request: ChatRequest, session: Session = Depends(get_session)):
    provider = None
    system = None

    if request.agent_id:
        agent = session.get(Agent, request.agent_id)

        if agent is None:
            raise HTTPException(status_code=404, detail="Agent not found")

        try:
            provider = await get_provider(agent.model_id)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error))

        system = agent.system_prompt

    result = await run_agent(request.message, request.history, provider, system)

    return {"response": result.text or "", "image": result.image, "steps": result.steps}