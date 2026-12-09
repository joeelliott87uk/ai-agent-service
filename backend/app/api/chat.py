import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers.registry import get_provider
from app.runtime.agents import run_agent

router = APIRouter()

MAX_MESSAGE_CHARS = 100_000
MAX_HISTORY_MESSAGES = 100


class HistoryMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=MAX_HISTORY_MESSAGES)
    agent_id: uuid.UUID | None = None


@router.post("/chat")
async def chat(request: ChatRequest, session: Session = Depends(get_session)):
    provider = None
    system = None
    allowed_tools = None

    if request.agent_id:
        agent = session.get(Agent, request.agent_id)

        if agent is None:
            raise HTTPException(status_code=404, detail="Agent not found")

        try:
            provider = await get_provider(agent.model_id)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error))

        system = agent.system_prompt
        allowed_tools = agent.tools

    history = [message.model_dump() for message in request.history]
    result = await run_agent(request.message, history, provider, system, allowed_tools)

    return {"response": result.text or "", "image": result.image, "steps": result.steps}