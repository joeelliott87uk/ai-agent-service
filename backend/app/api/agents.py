import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.media.headshots import (
    chat_image_urls,
    IMAGE_MODEL as HEADSHOT_MODEL,
    client_key,
    random_headshot_url,
    remove_chat_images,
    remove_headshot_file,
)
from app.auth.deps import current_user
from app.auth.owners import agent_for
from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers.registry import find_model
from app.runtime import ledger
from app.tools.catalog import tool_names

router = APIRouter(prefix="/agents")


class AgentCreate(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    name: str = Field(min_length=1)
    description: str = ""
    gender: Literal["female", "male", "non-binary"]
    model_id: str
    voice_id: str | None = None
    headshot: str = ""
    system_prompt: str = Field(min_length=1)
    tools: list[str] = Field(default_factory=tool_names)
    autonomous: bool = False
    adult: bool = False

    @field_validator("tools")
    @classmethod
    def known_tools(cls, names):
        unknown = [name for name in names if name not in tool_names()]

        if unknown:
            raise ValueError(f"Unknown tool: {', '.join(unknown)}")

        return list(dict.fromkeys(names))


class AgentOut(AgentCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    reasoning: str | None = None


async def check_model(model_id):
    try:
        model = await find_model(model_id)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    if model.kind != "chat":
        raise HTTPException(
            status_code=422,
            detail=f"{model_id} is a {model.kind} model and cannot run an agent",
        )

    return model


def find_agent(session, agent_id, user=None):
    return agent_for(session, agent_id, user)


@router.get("", response_model=list[AgentOut])
def list_agents(session: Session = Depends(get_session), user=Depends(current_user)):
    found = select(Agent).order_by(Agent.name)

    if user is not None:
        found = found.where(Agent.owner_id == user.id)

    return session.scalars(found).all()


@router.post("", response_model=AgentOut, status_code=201)
async def create_agent(request: AgentCreate, http_request: Request, session: Session = Depends(get_session), user=Depends(current_user)):
    await check_model(request.model_id)

    data = request.model_dump()
    spend = None

    if not data["headshot"]:
        with ledger.metered(HEADSHOT_MODEL) as spend:
            data["headshot"] = await random_headshot_url(
                data["name"], data["description"], data["gender"], client_key(http_request)
            )

    agent = Agent(**data, owner_id=user.id if user else None)
    session.add(agent)
    session.commit()

    if spend is not None and spend.spent > 0:
        ledger.record(session, ledger.HEADSHOT, spend, owner_id=agent.owner_id, agent_id=agent.id)
    session.refresh(agent)

    return agent


@router.get("/{agent_id}", response_model=AgentOut)
def get_agent(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    return find_agent(session, agent_id, user)


@router.put("/{agent_id}", response_model=AgentOut)
async def update_agent(agent_id: uuid.UUID, request: AgentCreate, session: Session = Depends(get_session), user=Depends(current_user)):
    agent = find_agent(session, agent_id, user)
    await check_model(request.model_id)
    old_headshot = agent.headshot

    for field, value in request.model_dump().items():
        setattr(agent, field, value)

    if agent.headshot != old_headshot:
        agent.appearance = None

    session.commit()
    session.refresh(agent)

    if old_headshot != agent.headshot:
        remove_headshot_file(old_headshot)

    return agent


@router.delete("/{agent_id}", status_code=204)
def delete_agent(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    agent = find_agent(session, agent_id, user)
    headshot = agent.headshot
    images = chat_image_urls(message for conversation in agent.conversations for message in conversation.messages)

    session.delete(agent)
    session.commit()

    remove_headshot_file(headshot)
    remove_chat_images(images)
