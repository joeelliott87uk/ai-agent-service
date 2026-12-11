import argparse
import asyncio
import copy

from app.evaluation.bench import report, store
from app.evaluation.bench.estimate import estimate
from app.evaluation.bench.runner import chosen_tasks, run_benchmark, scripted
from app.evaluation.bench.suggest import suggest
from app.evaluation.bench.tasks import KINDS, SIZES, TASKS
from app.providers.fake_provider import FakeProvider


def build_parser():
    parser = argparse.ArgumentParser(prog="python -m app.evaluation.bench", description="Benchmark models on fixed tasks and compare what a finished task costs.")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run tasks against a model and record the results")
    run.add_argument("--model", required=True, help="a model id, as listed at /models")
    run.add_argument("--reasoning", help="a reasoning level the model offers, such as low or high")
    run.add_argument("--size", action="append", choices=SIZES, help="only tasks of this size (can be given more than once)")
    run.add_argument("--kind", action="append", choices=KINDS, help="only code or everyday tasks")
    run.add_argument("--task", action="append", help="only this task (can be given more than once)")
    run.add_argument("--runs", type=int, default=1, help="runs per task")
    run.add_argument("--budget", type=float, help="dollars one run may spend before it is stopped")
    run.add_argument("--team", action="store_true", help="run each task with a lead, builders and a checker, to compare with one agent alone")
    run.add_argument("--checker", help="with --team: the model that checks every part (default: the builder's own)")

    commands.add_parser("tasks", help="list the tasks")
    commands.add_parser("table", help="print the comparison table")
    commands.add_parser("team", help="print how a team did against one agent alone on the same tasks")
    commands.add_parser("selftest", help="run every task with its known answer and no model, to prove the checks work")

    baseline = commands.add_parser("baseline", help="save the current results as the ones to beat, or check against them")
    baseline.add_argument("action", choices=["save", "check"])

    pick = commands.add_parser("suggest", help="suggest a model for a job")
    pick.add_argument("--size", choices=SIZES, default="medium")
    pick.add_argument("--kind", choices=KINDS)

    cost = commands.add_parser("estimate", help="estimate what a job will cost on a model")
    cost.add_argument("--model", required=True)
    cost.add_argument("--size", choices=SIZES, default="medium")
    cost.add_argument("--kind", choices=KINDS)

    return parser


async def run(args):
    from app.providers.registry import get_provider

    tasks = chosen_tasks(args.size, args.kind, args.task)

    if not tasks:
        raise SystemExit("No task matches. Use the tasks command to list them.")

    provider = await get_provider(args.model)
    print(f"Benchmark: {args.model}{' at ' + args.reasoning if args.reasoning else ''}{', as a team' if args.team else ''}, {len(tasks)} task(s), {args.runs} run(s) each\n")
    records = await run_benchmark(provider, args.model, args.reasoning, tasks, args.runs, budget_dollars=args.budget, team=args.team, checker_model=args.checker)

    if records:
        passed = sum(1 for record in records if record["passed"])
        print(f"\n{passed} of {len(records)} runs passed, ${sum(record['cost'] for record in records):.4f} spent.\n")
        print(report.team_table(store.load_runs()) if args.team else report.table(store.load_runs()))


async def selftest():
    """Every task, answered by a scripted model that writes the known answer. Nothing is saved and nothing is spent."""
    from app.evaluation.bench.runner import docker_ready, run_task

    with_run = docker_ready()
    failed = 0

    for task in TASKS:
        if task.needs_run and not with_run:
            print(f"skipped {task.name}: Docker is not running")
            continue

        record = await run_task(task, FakeProvider(copy.deepcopy(scripted(task))), "scripted", with_run=with_run, history=[])
        failed += not record["passed"]
        print(f"{'PASS' if record['passed'] else 'FAIL'}  {task.name}" + ("" if record["passed"] else f": {record['reason']}"))

    raise SystemExit(1 if failed else 0)


def main():
    args = build_parser().parse_args()
    history = store.load_runs()

    if args.command == "run":
        asyncio.run(run(args))
    elif args.command == "selftest":
        asyncio.run(selftest())
    elif args.command == "tasks":
        for task in TASKS:
            print(f"{task.name:26} {task.size:7} {task.kind:9} {'needs Docker' if task.needs_run else ''}")
    elif args.command == "table":
        print(report.table(history) + "\n\n" + report.task_table(history))
    elif args.command == "team":
        print(report.team_table(history))
    elif args.command == "baseline" and args.action == "save":
        store.save_baseline(report.baseline_of(history))
        print(f"Saved the baseline to {store.BASELINE_FILE.name}.")
    elif args.command == "baseline":
        worse = report.regressions(history, store.load_baseline())
        print("\n".join(worse) if worse else "Nothing is worse than the baseline.")

        raise SystemExit(1 if worse else 0)
    elif args.command == "suggest":
        found = suggest(history, args.size, args.kind)
        pick = found["pick"]
        print(f"Suggested: {pick['model']}{' at ' + pick['reasoning'] if pick['reasoning'] else ''}" if pick else "No suggestion yet.")
        print(found["basis"])
    elif args.command == "estimate":
        found = estimate(history, args.model, args.size, args.kind)
        print(f"About ${found['dollars']:.4f}, and up to ${found['high']:.4f}. Based on {found['basis']}.")


if __name__ == "__main__":
    main()
