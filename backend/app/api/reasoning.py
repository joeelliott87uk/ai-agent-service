import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.agents import AgentOut, check_model, find_agent
from app.api.permissions import can_change_model
from app.auth.deps import current_user
from app.persistence.database import get_session

router = APIRouter()


class ReasoningChoice(BaseModel):
    level: str | None = None  # None or empty means the model's own default


@router.put("/agents/{agent_id}/reasoning", response_model=AgentOut)
async def change_reasoning(agent_id: uuid.UUID, choice: ReasoningChoice, session: Session = Depends(get_session), user=Depends(current_user)):
    if not can_change_model():
        raise HTTPException(status_code=403, detail="You are not allowed to change an agent's reasoning")

    agent = find_agent(session, agent_id, user)
    model = await check_model(agent.model_id)
    level = (choice.level or "").strip().lower() or None

    if level and level not in model.reasoning:
        offered = ", ".join(model.reasoning) or "no levels"
        raise HTTPException(status_code=422, detail=f"{agent.model_id} does not offer the reasoning level {level} (it offers {offered})")

    agent.reasoning = level
    session.commit()
    session.refresh(agent)

    return agent