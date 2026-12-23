"""What real jobs cost. Every run of an agent is written down, and the next job is estimated from the ones before it,
so the estimate gets better as the service is used and nobody has to pay for test runs to get one."""
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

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


def spent_before(session, run_id):
    """What a run has cost so far, over every stretch of it, so one that is carried on starts from there and not from nothing."""
    return float(sum(dollars or 0 for dollars in session.scalars(select(JobCost.dollars).where(JobCost.run_id == run_id))))


def begin(session, agent, run_id, budget, guess):
    """Opens the run's line in the books as it starts, and keeps it up to date after every charge. So a run that is cut
    off by a crash or a restart has still been billed for what it spent, instead of vanishing from the books.
    Returns the line's id, or None if it could not be opened."""
    engine = session.get_bind()
    tokens = {"input": 0, "cached": 0, "output": 0}

    try:
        with Session(engine) as own:
            row = JobCost(
                agent_id=agent.id, run_id=run_id, model_id=agent.model_id, reasoning=agent.reasoning, autonomous=bool(agent.autonomous),
                status="running", dollars=round(budget.spent, 6), price_is_a_guess=budget.estimated, requests=budget.requests,
                estimate=guess["dollars"] if guess else None,
            )
            own.add(row)
            own.commit()
            row_id = row.id
    except Exception:
        log.exception("Could not open a run's line in the books")

        return None

    def save(usage):
        for part in tokens:
            tokens[part] += (usage or {}).get(part, 0)

        with Session(engine) as own:
            row = own.get(JobCost, row_id)

            if row is not None:
                row.dollars, row.requests, row.price_is_a_guess = round(budget.spent, 6), budget.requests, budget.estimated
                row.input_tokens, row.cached_tokens, row.output_tokens = tokens["input"], tokens["cached"], tokens["output"]
                own.commit()

    budget.on_spend = save

    return row_id


def record(session, agent, run_id, result, budget, seconds, guess, row_id=None):
    """Writes down what a run cost and returns the figures for the reply. A run whose line was opened when it started
    has that line finished off. Otherwise a line is added. Keeping the books must never be able to break a chat, so a
    failure here is only logged."""
    tokens = tokens_of(result)
    known = budget.requests > 0 or budget.extra_calls > 0  # some models do not report token counts, and then there is no cost to show
    budget.on_spend = None

    try:
        row = session.get(JobCost, row_id) if row_id is not None else None

        if row is not None:
            row.status, row.dollars, row.price_is_a_guess = status_for(result)[0], round(budget.spent, 6), budget.estimated
            row.input_tokens, row.cached_tokens, row.output_tokens = tokens["input"], tokens["cached"], tokens["output"]
            row.requests, row.steps, row.seconds = budget.requests, len(getattr(result, "steps", None) or []), round(seconds, 2)
        else:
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
