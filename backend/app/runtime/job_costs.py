"""What real jobs cost. Every run of an agent is written down, and the next job is estimated from the ones before it,
so the estimate gets better as the service is used and nobody has to pay for test runs to get one."""
import logging

from sqlalchemy import select

from app.evaluation.bench import store
from app.evaluation.bench.estimate import estimate, figure
from app.persistence.models import Agent, JobCost
from app.runtime.checkpoints import status_for

log = logging.getLogger(__name__)

RECENT_JOBS = 30  # how many of the newest jobs an estimate looks at, so an agent's old habits fade


def tokens_of(result):
    total = {"input": 0, "cached": 0, "output": 0}

    for entry in getattr(result, "trace", None) or []:
        for part in total:
            total[part] += (entry.get("usage") or {}).get(part, 0)

    return total


def job_totals(rows):
    """The cost of each job, newest first. The stretches of a run that was paused and carried on are added together."""
    totals = {}

    for row in rows:
        key = row.run_id or f"row-{row.id}"
        totals[key] = totals.get(key, 0.0) + row.dollars

    return list(totals.values())


def earlier(session, model_id, autonomous, agent_ids):
    rows = session.scalars(
        select(JobCost)
        .where(JobCost.agent_id.in_(agent_ids), JobCost.model_id == model_id, JobCost.autonomous == autonomous, JobCost.requests > 0)
        .order_by(JobCost.id.desc())
        .limit(RECENT_JOBS * 3)
    ).all()

    return job_totals(rows)[:RECENT_JOBS]


def plural(count, word):
    return f"{count} earlier {word}{'s' if count != 1 else ''}"


def estimate_for(session, agent):
    """What this agent's next job is likely to cost, with what the figure rests on. Its own past jobs on the same model
    come first, then the same owner's other agents on that model, and only then the benchmark or a first guess."""
    kind = "autonomous job" if agent.autonomous else "chat message"
    costs = earlier(session, agent.model_id, bool(agent.autonomous), [agent.id])

    if costs:
        return figure(costs, f"{plural(len(costs), kind)} by this agent on this model")

    owner = Agent.owner_id.is_(None) if agent.owner_id is None else Agent.owner_id == agent.owner_id
    others = session.scalars(select(Agent.id).where(owner)).all()
    costs = earlier(session, agent.model_id, bool(agent.autonomous), others)

    if costs:
        return figure(costs, f"{plural(len(costs), kind)} by your other agents on this model")

    return estimate(store.load_runs(), agent.model_id, "medium" if agent.autonomous else "small")


def record(session, agent, run_id, result, budget, seconds, guess):
    """Writes down what a run cost and returns the figures for the reply. It is added to the session and saved with the
    rest of the turn. Keeping the books must never be able to break a chat, so a failure here is only logged."""
    tokens = tokens_of(result)
    known = budget.requests > 0 or budget.extra_calls > 0  # some models do not report token counts, and then there is no cost to show

    try:
        session.add(JobCost(
            agent_id=agent.id, run_id=run_id, model_id=agent.model_id, reasoning=agent.reasoning, autonomous=bool(agent.autonomous),
            status=status_for(result)[0], dollars=round(budget.spent, 6), price_is_a_guess=budget.estimated,
            input_tokens=tokens["input"], cached_tokens=tokens["cached"], output_tokens=tokens["output"],
            requests=budget.requests, steps=len(getattr(result, "steps", None) or []), seconds=round(seconds, 2),
            estimate=guess["dollars"] if guess else None,
        ))
    except Exception:
        log.exception("Could not record what a run cost")

    return {
        "dollars": round(budget.spent, 6) if known else None,
        "estimate": guess["dollars"] if guess else None,
        "high": guess["high"] if guess else None,
        "basis": guess["basis"] if guess else None,
        "over": bool(known and guess and budget.spent > guess["high"]),
        "price_is_a_guess": budget.estimated,
        "tokens": tokens,
        "extras": {kind: round(dollars, 6) for kind, dollars in budget.extras.items()},  # images and web searches, already in dollars above
    }
