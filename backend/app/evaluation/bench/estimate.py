import statistics

from app.runtime import pricing

# Tokens a job of each size tends to use, as (input, cached, output). Only used before any benchmark run exists to go on,
# and set high on purpose so the first estimates err towards too much
FIRST_GUESS = {
    "small": {"input": 40_000, "cached": 20_000, "output": 4_000},
    "medium": {"input": 250_000, "cached": 150_000, "output": 15_000},
    "large": {"input": 1_200_000, "cached": 800_000, "output": 60_000},
}
HEADROOM = 1.5  # the high figure when there are too few runs to see a spread


def prices_of(model_id):
    return pricing.price_for(model_id) or pricing.fallback_price()


def rows_for(history, **wanted):
    return [
        run for run in history
        if all(run.get(key) == value for key, value in wanted.items()) and run.get("cost") is not None and run.get("mode") != "team"  # a job is estimated from one agent's runs
    ]


def figure(costs, basis):
    costs = sorted(costs)
    likely = statistics.median(costs)
    high = max(costs) if len(costs) >= 3 else likely * HEADROOM

    return {"dollars": round(likely, 4), "high": round(max(high, likely), 4), "basis": basis, "runs": len(costs)}


def estimate(history, model_id, size, kind=None, task=None, level=None):
    """What a job is likely to cost before it starts, and what the guess rests on. The closest evidence wins: this task on
    this model, then jobs of the same size and kind on this model, then the same jobs on other models re-priced for this one,
    and only with nothing to go on, a fixed guess for the size."""
    if task:
        same = rows_for(history, task=task, model=model_id, **({"reasoning": level} if level else {}))

        if same:
            return figure([run["cost"] for run in same], f"{len(same)} earlier run{'s' if len(same) != 1 else ''} of this task on this model")

    for label, wanted in (
        (f"{size} {kind} jobs", {"size": size, "kind": kind} if kind else None),
        (f"{size} jobs", {"size": size}),
    ):
        if wanted is None:
            continue

        same = rows_for(history, model=model_id, **wanted)

        if same:
            return figure([run["cost"] for run in same], f"{len(same)} earlier {label} on this model")

    others = [run for run in rows_for(history, size=size) if run.get("tokens")]

    if others:
        prices = prices_of(model_id)

        return figure(
            [pricing.cost_of(prices, run["tokens"]) for run in others],
            f"{len(others)} earlier {size} jobs on other models, re-priced for this one",
        )

    guess = pricing.cost_of(prices_of(model_id), FIRST_GUESS.get(size, FIRST_GUESS["medium"]))

    return {"dollars": round(guess, 4), "high": round(guess * HEADROOM, 4), "basis": f"a first guess for a {size} job, with no runs to go on yet", "runs": 0}
