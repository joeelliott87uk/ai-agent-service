import asyncio
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.evaluation.bench import store
from app.evaluation.bench.estimate import estimate
from app.evaluation.bench.tasks import TASKS
from app.runtime import pricing, reasoning
from app.runtime.agents import run_agent
from app.runtime.pricing import Budget
from app.runtime.types import ModelReply, ToolCall
from app.tools import sandbox_tools

BENCH_ROOT = store.BACKEND / "workspace" / "_bench"  # every run gets its own folder in here, removed afterwards
CHECK_FILE = "_hidden_check.py"
CHECK_SECONDS = 120
BUDGET_DOLLARS = {"small": 1.0, "medium": 3.0, "large": 8.0}  # a run stops once it has spent this much
DEADLINE_SECONDS = {"small": 600, "medium": 1800, "large": 3600}
SYSTEM = (
    "You are working alone on one task in your workspace folder. Nobody is there to answer questions, so make sensible choices and carry on. "
    "Do the whole task, check your own work before you finish, then reply with one short sentence saying what you did."
)
TRAIL_STEPS = 60  # how many of a run's last steps are kept in its record
TRAIL_CHARS = 100
FILE_TOOLS = ["read_file", "write_file"]  # editing, listing and searching come with these


def docker_ready(runner=sandbox_tools.run_docker):
    """True when commands can be run in the sandbox. Without it, the tasks that need to run code are skipped."""
    try:
        code, _, _ = runner(["version", "--format", "{{.Server.Version}}"], 20)
    except Exception:
        return False

    return code == 0


async def run_hidden(workspace, script):
    """Runs a task's hidden check in the sandbox and returns why it failed, or None. The script only exists in the
    workspace while it runs, after the agent has finished."""
    target = Path(workspace) / CHECK_FILE
    target.write_text(script, encoding="utf-8", newline="\n")

    try:
        output = await sandbox_tools.run_command(f"python3 {CHECK_FILE}", workspace=Path(workspace), timeout=CHECK_SECONDS, dev=True)
    finally:
        target.unlink(missing_ok=True)

    if output.startswith("Exit code 0."):
        return None

    return last_line(output)


def last_line(output):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    wanted = next((line for line in reversed(lines) if re.match(r"\w*(Error|Exception)\b", line)), lines[-1] if lines else "the hidden check failed")

    return f"hidden check failed: {wanted[:300]}"


def skipped_reason(task, with_run):
    if task.needs_run and not with_run:
        return "it needs the Docker sandbox to run code, and Docker is not running"

    return None


def set_up(task, root=None):
    workspace = Path(root or BENCH_ROOT) / f"{task.name}-{uuid.uuid4().hex[:8]}"
    workspace.mkdir(parents=True)

    for name, content in task.files.items():
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")

    return workspace


async def judge(task, workspace, result, hidden=run_hidden):
    """Why the run failed, or None when it passed."""
    if result is not None and result.stopped_early:
        return f"stopped early ({result.stop_reason})"

    if task.check is not None and (reason := task.check(workspace)):
        return reason

    if task.hidden is not None:
        return await hidden(workspace, task.hidden)

    return None


def tokens_of(result):
    total = {"input": 0, "cached": 0, "output": 0}

    for entry in result.trace if result else []:
        for part in total:
            total[part] += (entry.get("usage") or {}).get(part, 0)

    return total


def trail_of(result):
    """What the agent did, one short line per step, so a failed run can be understood afterwards without running it again."""
    lines = []

    for step in (result.steps if result else [])[-TRAIL_STEPS:]:
        arguments = step["arguments"] if isinstance(step["arguments"], dict) else {}
        what = arguments.get("command") or arguments.get("path") or arguments.get("pattern") or ""
        outcome = " ".join(str(step["result"]).split())
        lines.append(f"{step['tool']} {str(what)[:TRAIL_CHARS]} -> {outcome[:TRAIL_CHARS]}")

    return lines


def scripted(task):
    """The replies a model would give if it simply wrote the task's known answer. It lets the whole benchmark be run
    end to end with no model and no cost, which is how the tasks and their checks are themselves tested."""
    writes = [
        ModelReply(tool_calls=[ToolCall(id=str(number), name="write_file", arguments={"path": path, "content": content, "overwrite": True})])
        for number, (path, content) in enumerate(task.solution.items(), 1)
    ]

    return writes + [ModelReply(message="Done.")]


async def run_task(task, provider, model_id, level=None, with_run=True, budget_dollars=None, history=None, root=None, hidden=run_hidden):
    """Runs one task once and returns its record: whether it passed, what it cost and how long it took."""
    history = history if history is not None else store.load_runs()
    guess = estimate(history, model_id, task.size, task.kind, task.name, level)
    budget = Budget(model_id, budget_dollars or BUDGET_DOLLARS[task.size])
    workspace = set_up(task, root)
    reasoning.chosen.set(level)
    pricing.current_budget.set(budget)
    result = None
    started = time.perf_counter()

    try:
        result = await run_agent(
            task.prompt, provider=provider, system=SYSTEM, allowed_tools=FILE_TOOLS + (["run_command"] if with_run else []),
            workspace=workspace, trusted=True, max_steps=task.max_steps, deadline_seconds=DEADLINE_SECONDS[task.size], budget=budget,
        )
        seconds = time.perf_counter() - started
        reason = await judge(task, workspace, result, hidden)
    except Exception as error:
        seconds = time.perf_counter() - started
        reason = f"error: {error}"
    finally:
        reasoning.chosen.set(None)
        await asyncio.to_thread(shutil.rmtree, workspace, True)

    return {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "task": task.name, "size": task.size, "kind": task.kind, "model": model_id, "reasoning": level,
        "passed": reason is None, "reason": reason,
        "cost": round(budget.spent, 6), "price_is_a_guess": budget.estimated,
        "estimate": guess["dollars"], "estimate_basis": guess["basis"], "over_estimate": budget.spent > guess["high"],
        "tokens": tokens_of(result), "requests": budget.requests, "seconds": round(seconds, 2),
        "steps": len(result.steps) if result else 0,
        "failed_calls": sum(1 for entry in result.trace if not entry.get("ok")) if result else 0,
        "stopped_early": bool(result and result.stopped_early), "stop_reason": result.stop_reason if result else None,
        "trail": trail_of(result),
    }


def chosen_tasks(sizes=None, kinds=None, names=None):
    if names:
        return [task for task in TASKS if task.name in names]

    return [task for task in TASKS if (not sizes or task.size in sizes) and (not kinds or task.kind in kinds)]


async def run_benchmark(
    provider, model_id, level=None, tasks=None, runs=1, with_run=None, budget_dollars=None, show=print, runs_file=None, root=None, hidden=run_hidden,
):
    """Runs each task the given number of times, saving every record as it finishes so nothing is lost if a run is cut short."""
    with_run = docker_ready() if with_run is None else with_run
    history = store.load_runs(runs_file)
    records = []

    for task in tasks if tasks is not None else TASKS:
        if why := skipped_reason(task, with_run):
            show(f"skipped {task.name}: {why}")
            continue

        for number in range(runs):
            record = await run_task(task, provider, model_id, level, with_run, budget_dollars, history, root, hidden)
            store.save_run(record, runs_file)
            history.append(record)
            records.append(record)
            show(
                f"{task.name} run {number + 1}/{runs}: {'PASS' if record['passed'] else 'FAIL'}  ${record['cost']:.4f} "
                f"(estimate ${record['estimate']:.4f}, from {record['estimate_basis']})  {record['seconds']:.0f}s  {record['steps']} steps"
                + ("" if record["passed"] else f"\n    {str(record['reason'])[:200]}")
            )

    return records
