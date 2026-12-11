import statistics

MIN_RUNS = 3  # fewer runs than this is not enough to recommend a model on
MIN_PASS_RATE = 0.8


def options(history):
    """One line per model and reasoning level: how often it finished the job and what a finished job cost."""
    groups = {}

    for run in history:
        groups.setdefault((run["model"], run.get("reasoning")), []).append(run)

    found = []

    for (model, level), runs in groups.items():
        passed = sum(1 for run in runs if run.get("passed"))
        cost = sum(run.get("cost") or 0 for run in runs)

        found.append({
            "model": model,
            "reasoning": level,
            "runs": len(runs),
            "passed": passed,
            "pass_rate": round(passed / len(runs), 3),
            "cost_per_finished": round(cost / passed, 4) if passed else None,  # failed runs are paid for too, so they count
            "median_seconds": round(statistics.median(run.get("seconds") or 0 for run in runs), 1),
        })

    return found


def suggest(history, size, kind=None):
    """The model to use for a job of this size and kind: the cheapest per finished job among those that finish reliably.
    It says what it rests on, and says so plainly when the evidence is thin."""
    scopes = [(f"{size} {kind} jobs", lambda run: run.get("size") == size and run.get("kind") == kind)] if kind else []
    scopes += [(f"{size} jobs", lambda run: run.get("size") == size), ("jobs of every size", lambda run: True)]

    for label, wanted in scopes:
        ranked = options([run for run in history if wanted(run) and run.get("mode") != "team"])  # the suggestion is for one agent working alone

        if ranked:
            break
    else:
        return {"pick": None, "ranked": [], "confident": False, "basis": "No benchmark runs yet. Run the benchmark to get a suggestion."}

    proven = [option for option in ranked if option["runs"] >= MIN_RUNS and option["pass_rate"] >= MIN_PASS_RATE]

    if proven:
        ranked.sort(key=lambda option: (option not in proven, option["cost_per_finished"] or float("inf"), -option["pass_rate"]))
        pick = ranked[0]
        basis = (
            f"Cheapest per finished job among models that passed at least {MIN_PASS_RATE:.0%} of {label}: "
            f"{pick['passed']} of {pick['runs']} passed at ${pick['cost_per_finished']:.4f} each."
        )
    else:
        ranked.sort(key=lambda option: (-option["pass_rate"], option["cost_per_finished"] or float("inf")))
        pick = ranked[0]
        basis = (
            f"Best pass rate so far on {label} ({pick['passed']} of {pick['runs']}), but no model has yet passed "
            f"{MIN_PASS_RATE:.0%} over {MIN_RUNS} or more runs, so treat this as a first guess."
        )

    return {"pick": pick, "ranked": ranked, "confident": bool(proven), "basis": basis}
