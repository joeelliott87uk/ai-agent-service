"""The ledger for money spent outside any run. A paid request made from a form, such as generating a headshot, is
metered the same way a run is and then written down with what it was for and whose it was."""
import logging
from contextlib import contextmanager

from sqlalchemy import func, select

from app.persistence.models import Agent, JobCost, UsageEntry
from app.runtime.pricing import Budget, current_budget

log = logging.getLogger(__name__)

HEADSHOT = "agent_headshot_creation"


@contextmanager
def metered(model_id):
    """Counts what is spent inside the block. Anything that charges the run in progress charges this instead."""
    budget = Budget(model_id)
    token = current_budget.set(budget)

    try:
        yield budget
    finally:
        current_budget.reset(token)


def record(session, context, budget, owner_id=None, agent_id=None):
    """Writes down what a metered block spent, one line per kind of spend. Returns the dollars written. Keeping the
    books must never break the thing being paid for, so a failure here is only logged."""
    lines = dict(budget.extras)
    tokens = budget.spent - sum(lines.values())

    if tokens > 0:
        lines["tokens"] = tokens

    try:
        for kind, dollars in lines.items():
            session.add(UsageEntry(
                owner_id=owner_id, agent_id=agent_id, context=context, kind=kind, model_id=budget.model_id,
                dollars=round(dollars, 6), price_is_a_guess=budget.estimated,
            ))

        session.commit()
    except Exception:
        log.exception("Could not record spend for %s", context)
        session.rollback()

        return 0.0

    return round(sum(lines.values()), 6)


def totals(session, user=None):
    """Everything spent, added up: what runs cost, and what was spent outside them by what it was for. With sign-in on,
    only the signed-in user's own."""
    jobs = select(func.coalesce(func.sum(JobCost.dollars), 0.0))
    outside = select(UsageEntry.context, func.sum(UsageEntry.dollars), func.count()).group_by(UsageEntry.context)

    if user is not None:
        jobs = jobs.where(JobCost.agent_id.in_(select(Agent.id).where(Agent.owner_id == user.id)))
        outside = outside.where(UsageEntry.owner_id == user.id)

    spent_on_jobs = round(session.scalar(jobs) or 0.0, 6)
    by_context = {context: {"dollars": round(dollars, 6), "entries": count} for context, dollars, count in session.execute(outside)}

    return {
        "jobs": spent_on_jobs,
        "outside_jobs": by_context,
        "total": round(spent_on_jobs + sum(item["dollars"] for item in by_context.values()), 6),
    }
