import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.runtime import swarm
from app.auth.deps import current_user
from app.auth.owners import agent_for
from app.persistence.database import get_session
from app.runtime import currency, job_costs, ledger, pricing

router = APIRouter()


@router.get("/agents/{agent_id}/estimate")
def next_job_estimate(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """What this agent's next job is likely to cost, shown before it starts. An autonomous job also has a hard cap."""
    agent = agent_for(session, agent_id, user)
    found = job_costs.estimate_for(session, agent)

    return {
        **found,
        "cap": swarm.load(session, agent.owner_id)["job_budget_dollars"] if agent.autonomous else None,
        "price_is_a_guess": pricing.lookup(agent.model_id) is None,
    }


@router.get("/usage")
def usage(session: Session = Depends(get_session), user=Depends(current_user)):
    """Everything spent, added up: on runs, and outside them by what it was for (such as headshots made from the agent form)."""
    return ledger.totals(session, user)


@router.get("/currency")
def display_currency():
    """The currency costs are shown in, and how many of it one dollar buys. Every figure the API returns stays in dollars."""
    return currency.current()
