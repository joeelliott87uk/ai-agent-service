from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import swarm

router = APIRouter(prefix="/settings")


class SwarmSettings(BaseModel):
    """The limits on agents recruiting helpers. They belong to whoever is signed in and apply to that person's agents."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = swarm.DEFAULTS["enabled"]
    confirm: bool = swarm.DEFAULTS["confirm"]
    max_helpers: int = Field(default=swarm.DEFAULTS["max_helpers"], ge=0, le=20)
    max_depth: int = Field(default=swarm.DEFAULTS["max_depth"], ge=1, le=3)
    helper_budget_dollars: float = Field(default=swarm.DEFAULTS["helper_budget_dollars"], gt=0, le=1000)
    helper_steps: int = Field(default=swarm.DEFAULTS["helper_steps"], ge=1, le=500)
    team_enabled: bool = swarm.DEFAULTS["team_enabled"]
    max_parts: int = Field(default=swarm.DEFAULTS["max_parts"], ge=1, le=30)
    check_rounds: int = Field(default=swarm.DEFAULTS["check_rounds"], ge=1, le=5)
    builders_at_once: int = Field(default=swarm.DEFAULTS["builders_at_once"], ge=1, le=10)
    job_budget_dollars: float = Field(default=swarm.DEFAULTS["job_budget_dollars"], gt=0, le=10000)
    spend_check_dollars: float = Field(default=swarm.DEFAULTS["spend_check_dollars"], ge=0, le=10000)
    images_without_asking: int = Field(default=swarm.DEFAULTS["images_without_asking"], ge=0, le=500)
    image_model: str = Field(default=swarm.DEFAULTS["image_model"], max_length=100)
    helper_own_workspace: bool = swarm.DEFAULTS["helper_own_workspace"]
    checker_model: str = Field(default=swarm.DEFAULTS["checker_model"], max_length=100)


@router.get("/swarm")
def get_swarm_settings(session: Session = Depends(get_session), user=Depends(current_user)):
    return swarm.load(session, user.id if user else None)


@router.put("/swarm")
def set_swarm_settings(body: SwarmSettings, session: Session = Depends(get_session), user=Depends(current_user)):
    return swarm.save(session, user.id if user else None, body.model_dump())
