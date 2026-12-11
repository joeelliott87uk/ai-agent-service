import statistics

from app.evaluation.bench.store import solo, team
from app.evaluation.bench.suggest import options

RECENT_RUNS = 3  # how many of the newest runs of each task count towards the table, so old code does not drag on new
PASS_DROP = 0.1  # a pass rate this much lower than the baseline is a regression
COST_RISE = 0.25  # and so is a finished job costing this much more


def recent(history, per=RECENT_RUNS):
    """The newest few runs of every task for every model and level, in their original order."""
    kept = {}

    for run in history:
        kept.setdefault((run["task"], run["model"], run.get("reasoning")), []).append(run)

    chosen = {id(run) for runs in kept.values() for run in runs[-per:]}

    return [run for run in history if id(run) in chosen]


def summary(history):
    """One row per model and reasoning level over the recent runs of one agent working alone, best first."""
    runs = recent(solo(history))
    rows = options(runs)

    for row in rows:
        mine = [run for run in runs if run["model"] == row["model"] and run.get("reasoning") == row["reasoning"]]
        row["tasks"] = len({run["task"] for run in mine})
        row["tasks_passed"] = len({run["task"] for run in mine if run.get("passed")})
        row["median_steps"] = statistics.median(run.get("steps") or 0 for run in mine)
        row["tokens_per_run"] = round(statistics.mean(sum((run.get("tokens") or {}).get(part, 0) for part in ("input", "output")) for run in mine))
        row["over_estimate"] = sum(1 for run in mine if run.get("over_estimate"))
        row["price_is_a_guess"] = any(run.get("price_is_a_guess") for run in mine)

    return sorted(rows, key=lambda row: (-row["pass_rate"], row["cost_per_finished"] or float("inf")))


def money(amount):
    return "n/a" if amount is None else f"${amount:.4f}" if amount < 1 else f"${amount:.2f}"


def duration(seconds):
    return f"{seconds:.0f}s" if seconds < 120 else f"{seconds / 60:.1f}m"


def table(history):
    rows = summary(history)

    if not rows:
        return "No benchmark runs yet."

    lines = [
        "| Model | Reasoning | Tasks passed | Runs passed | Cost per finished task | Median time | Median steps | Tokens per run | Over estimate |",
        "|---|---|---|---|---|---|---|---|---|",
    ]

    for row in rows:
        lines.append(
            f"| {row['model']}{' *' if row['price_is_a_guess'] else ''} | {row['reasoning'] or 'default'} | {row['tasks_passed']}/{row['tasks']} | "
            f"{row['passed']}/{row['runs']} ({row['pass_rate']:.0%}) | {money(row['cost_per_finished'])} | {duration(row['median_seconds'])} | "
            f"{row['median_steps']:g} | {row['tokens_per_run']:,} | {row['over_estimate']}/{row['runs']} |"
        )

    if any(row["price_is_a_guess"] for row in rows):
        lines += ["", "\\* No price is known for this model, so its cost uses a high default. Put its price in prices.json."]

    return "\n".join(lines)


def task_table(history):
    """Which tasks each model passes, so a weak spot is visible instead of hidden in an average."""
    runs = recent(solo(history))
    columns = sorted({(run["model"], run.get("reasoning")) for run in runs}, key=lambda column: (column[0], column[1] or ""))
    tasks = list(dict.fromkeys(run["task"] for run in runs))

    if not runs:
        return "No benchmark runs yet."

    lines = [
        "| Task | " + " | ".join(f"{model}{' ' + level if level else ''}" for model, level in columns) + " |",
        "|---|" + "---|" * len(columns),
    ]

    for task in tasks:
        cells = []

        for model, level in columns:
            mine = [run for run in runs if run["task"] == task and run["model"] == model and run.get("reasoning") == level]
            cells.append(f"{sum(1 for run in mine if run.get('passed'))}/{len(mine)}" if mine else "")

        lines.append(f"| {task} | " + " | ".join(cells) + " |")

    return "\n".join(lines)


def key_of(row):
    return f"{row['model']}|{row['reasoning'] or ''}"


def baseline_of(history):
    return {key_of(row): {"pass_rate": row["pass_rate"], "cost_per_finished": row["cost_per_finished"], "runs": row["runs"]} for row in summary(history)}


def regressions(history, baseline):
    """What has got worse than the saved baseline, one sentence each. Empty when nothing has."""
    found = []

    for row in summary(history):
        before = baseline.get(key_of(row))

        if not before:
            continue

        name = f"{row['model']}{' ' + row['reasoning'] if row['reasoning'] else ''}"

        if row["pass_rate"] < before["pass_rate"] - PASS_DROP:
            found.append(f"{name}: pass rate fell from {before['pass_rate']:.0%} to {row['pass_rate']:.0%}")

        was, now = before.get("cost_per_finished"), row["cost_per_finished"]

        if was and now and now > was * (1 + COST_RISE):
            found.append(f"{name}: cost per finished task rose from {money(was)} to {money(now)}")
        elif was and now is None:
            found.append(f"{name}: no task finished, where the baseline cost {money(was)} per finished task")

    return found


def side(runs):
    """How one way of working did over some runs."""
    passed = [run for run in runs if run.get("passed")]

    return {
        "runs": len(runs), "passed": len(passed), "pass_rate": len(passed) / len(runs),
        "cost_per_finished": sum(run.get("cost") or 0 for run in runs) / len(passed) if passed else None,
        "median_seconds": statistics.median(run.get("seconds") or 0 for run in runs),
    }


def team_rows(history):
    """A team against one agent alone, for every model and level that has done the same tasks both ways. Only those shared tasks count."""
    alone, together = recent(solo(history)), recent(team(history))
    rows = []

    for model, level in sorted({(run["model"], run.get("reasoning")) for run in together}, key=lambda pair: (pair[0], pair[1] or "")):
        mine = [run for run in together if run["model"] == model and run.get("reasoning") == level]
        theirs = [run for run in alone if run["model"] == model and run.get("reasoning") == level]
        shared = {run["task"] for run in mine} & {run["task"] for run in theirs}

        if not shared:
            continue

        single, crew = side([run for run in theirs if run["task"] in shared]), side([run for run in mine if run["task"] in shared])

        if crew["pass_rate"] != single["pass_rate"]:
            verdict = "team" if crew["pass_rate"] > single["pass_rate"] else "single"
        elif crew["median_seconds"] != single["median_seconds"]:
            verdict = "team" if crew["median_seconds"] < single["median_seconds"] else "single"
        else:
            verdict = "level"

        rows.append({"model": model, "reasoning": level, "tasks": len(shared), "single": single, "team": crew, "better": verdict})

    return rows


def team_table(history):
    """The table that answers whether a team beats one agent: first on jobs finished, then on time."""
    rows = team_rows(history)

    if not rows:
        return "No task has been run both by one agent and by a team on the same model yet."

    lines = [
        "| Model | Reasoning | Shared tasks | Single: passed | Team: passed | Single: cost per finished | Team: cost per finished | Single: median time | Team: median time | Better |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]

    for row in rows:
        single, crew = row["single"], row["team"]
        lines.append(
            f"| {row['model']} | {row['reasoning'] or 'default'} | {row['tasks']} | {single['passed']}/{single['runs']} ({single['pass_rate']:.0%}) | "
            f"{crew['passed']}/{crew['runs']} ({crew['pass_rate']:.0%}) | {money(single['cost_per_finished'])} | {money(crew['cost_per_finished'])} | "
            f"{duration(single['median_seconds'])} | {duration(crew['median_seconds'])} | {row['better']} |"
        )

    return "\n".join(lines)
