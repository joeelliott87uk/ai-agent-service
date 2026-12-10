import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.agents import AgentOut, check_model, find_agent
from app.auth.deps import current_user
from app.persistence.database import get_session

router = APIRouter()


def can_change_model():
    """Everyone may for now, because there are no accounts yet. When there are, this is where it is decided."""
    return True


class ModelChoice(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    model_id: str


@router.get("/permissions")
def permissions():
    return {"change_model": can_change_model()}


@router.put("/agents/{agent_id}/model", response_model=AgentOut)
async def change_model(agent_id: uuid.UUID, choice: ModelChoice, session: Session = Depends(get_session), user=Depends(current_user)):
    if not can_change_model():
        raise HTTPException(status_code=403, detail="You are not allowed to change an agent's model")

    agent = find_agent(session, agent_id, user)
    model = await check_model(choice.model_id)

    agent.model_id = choice.model_id

    if agent.reasoning not in model.reasoning:
        agent.reasoning = None  # the new model does not offer the level that was chosen for the old one

    session.commit()
    session.refresh(agent)

    return agent