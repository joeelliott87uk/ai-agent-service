import asyncio
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.evaluation.bench import report, runner, store
from app.evaluation.bench.__main__ import build_parser
from app.evaluation.bench.estimate import FIRST_GUESS, estimate
from app.evaluation.bench.suggest import suggest
from app.evaluation.bench.tasks import CALC_SOLUTION, EXPENSES_SOLUTION, RESEARCH_SOLUTION, TASKS, Task, find_task
from app.providers.fake_provider import FakeProvider
from app.runtime import pricing
from app.runtime.types import ModelReply, ToolCall
from app.tools import sandbox_tools
from main import app

PRICED = "gpt-6.2-sol"  # a model the built-in table has a price for


async def local_hidden(workspace, script):
    """Stands in for the sandbox: runs a hidden check with this Python, in the task's own folder."""
    target = Path(workspace) / runner.CHECK_FILE
    target.write_text(script, encoding="utf-8")
    done = subprocess.run([sys.executable, target.name], cwd=workspace, capture_output=True, text=True, timeout=60)
    target.unlink()

    return None if done.returncode == 0 else runner.last_line(done.stdout + done.stderr)


def answered(task, root, files=None):
    workspace = runner.set_up(task, root)

    for name, content in (task.solution if files is None else files).items():
        (workspace / name).parent.mkdir(parents=True, exist_ok=True)
        (workspace / name).write_text(content, encoding="utf-8")

    return workspace


def verdict(task, workspace):
    return asyncio.run(runner.judge(task, workspace, None, local_hidden))


def record(task="slugify", model="m1", level=None, passed=True, cost=0.10, size="small", kind="code", seconds=10, tokens=None, **extra):
    return {
        "task": task, "model": model, "reasoning": level, "passed": passed, "cost": cost, "size": size, "kind": kind,
        "seconds": seconds, "steps": 4, "tokens": tokens or {"input": 1000, "cached": 0, "output": 100}, **extra,
    }


# The tasks themselves: every check must pass a right answer and fail a missing or wrong one.

@pytest.mark.parametrize("task", TASKS, ids=lambda task: task.name)
def test_every_task_passes_with_its_known_answer(task, tmp_path):
    assert verdict(task, answered(task, tmp_path)) is None


@pytest.mark.parametrize("task", TASKS, ids=lambda task: task.name)
def test_every_task_fails_when_nothing_was_done(task, tmp_path):
    assert verdict(task, answered(task, tmp_path, {}))


def test_task_names_are_unique_and_every_task_can_be_checked():
    assert len({task.name for task in TASKS}) == len(TASKS)
    assert all((task.check or task.hidden) and task.solution for task in TASKS)
    assert {task.size for task in TASKS} == {"small", "medium", "large"} and {task.kind for task in TASKS} == {"code", "everyday"}
    assert find_task("slugify").needs_run and not find_task("clean-contacts").needs_run and find_task("nope") is None


def test_changing_the_visible_tests_does_not_pass_the_task(tmp_path):
    task = find_task("fix-failing-tests")
    cheat = {"calc.py": CALC_SOLUTION, "test_calc.py": "def test_nothing():\n    pass\n"}

    assert "the tests were changed" in verdict(task, answered(task, tmp_path, cheat))


def test_an_expense_report_that_counts_the_wrong_month_fails(tmp_path):
    task = find_task("expense-report")
    wrong = EXPENSES_SOLUTION.replace("93.90", "120.90").replace("260.55", "287.55")

    assert verdict(task, answered(task, tmp_path, {"report.md": wrong}))


def test_a_brief_that_trusts_the_unchecked_source_fails(tmp_path):
    task = find_task("research-brief")
    fooled = RESEARCH_SOLUTION.replace('The blog draft\'s "nearly 70%" is unchecked and is not used here.', "Nearly 70% use it weekly.")

    assert "70%" in verdict(task, answered(task, tmp_path, {"brief.md": fooled}))


# One run, through the real agent loop.

def test_a_scripted_run_passes_and_records_what_it_cost(tmp_path):
    task = find_task("clean-contacts")
    usage = {"input": 2000, "cached": 500, "output": 300}
    script = copy.deepcopy(runner.scripted(task))
    script[0].usage = usage

    result = asyncio.run(runner.run_task(task, FakeProvider(script), PRICED, level="high", with_run=False, history=[], root=tmp_path))

    assert result["passed"] and result["reason"] is None
    assert (result["task"], result["size"], result["kind"], result["model"], result["reasoning"]) == ("clean-contacts", "small", "everyday", PRICED, "high")
    assert result["cost"] == round(pricing.cost_of(pricing.price_for(PRICED), usage), 6) and result["cost"] > 0
    assert result["tokens"] == usage and result["requests"] == 1 and result["steps"] == 1
    assert not result["price_is_a_guess"] and not result["stopped_early"] and result["failed_calls"] == 0
    assert result["estimate_basis"].startswith("a first guess") and result["over_estimate"] is False
    assert result["trail"] == ["write_file clean.csv -> Wrote 131 bytes to clean.csv."]
    assert list(tmp_path.iterdir()) == []  # the run's folder is removed afterwards


def test_a_run_that_writes_the_wrong_thing_fails_with_the_reason(tmp_path):
    task = find_task("clean-contacts")
    script = [
        ModelReply(tool_calls=[ToolCall(id="1", name="write_file", arguments={"path": "clean.csv", "content": "name,email,city\n", "overwrite": True})]),
        ModelReply(message="Done."),
    ]

    result = asyncio.run(runner.run_task(task, FakeProvider(script), "unknown-model", with_run=False, history=[], root=tmp_path))

    assert not result["passed"] and "wrong rows" in result["reason"]
    assert result["price_is_a_guess"]


def test_a_run_cut_off_by_its_step_limit_fails_even_if_the_files_are_right(tmp_path):
    task = Task(name="one-step", size="small", kind="everyday", prompt="p", check=lambda workspace: None, max_steps=1)
    script = [ModelReply(tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "x.txt", "start_line": 0, "end_line": 0})])]

    result = asyncio.run(runner.run_task(task, FakeProvider(script), "m", with_run=False, history=[], root=tmp_path))

    assert not result["passed"] and result["reason"] == "stopped early (step_limit)" and result["stopped_early"]


def test_a_run_that_crashes_is_recorded_as_a_failure(tmp_path):
    task = find_task("clean-contacts")

    result = asyncio.run(runner.run_task(task, FakeProvider([]), "m", with_run=False, history=[], root=tmp_path))

    assert not result["passed"] and result["reason"].startswith("error:") and result["steps"] == 0


def test_a_task_that_runs_code_is_only_offered_the_command_tool_when_the_sandbox_is_there(tmp_path):
    task = find_task("clean-contacts")
    without, with_it = FakeProvider(runner.scripted(task)), FakeProvider(runner.scripted(task))

    asyncio.run(runner.run_task(task, without, "m", with_run=False, history=[], root=tmp_path))
    asyncio.run(runner.run_task(task, with_it, "m", with_run=True, history=[], root=tmp_path))

    assert "run_command" not in without.tool_names[0] and "run_command" in with_it.tool_names[0]
    assert {"read_file", "write_file", "edit_file", "list_files", "search_files"} <= set(without.tool_names[0])
    assert "open_pull_request" not in with_it.tool_names[0] and "web_fetch" not in with_it.tool_names[0]


def test_the_trail_keeps_a_short_line_for_each_of_the_last_steps():
    class Result:
        steps = [{"tool": "run_command", "arguments": {"command": "python3 -m pytest " + "x" * 200}, "result": "Exit code 1.\n  No module\n named pytest"}] * 70

    trail = runner.trail_of(Result())

    assert len(trail) == runner.TRAIL_STEPS and runner.trail_of(None) == []
    assert trail[0].startswith("run_command python3 -m pytest xxx") and trail[0].endswith("-> Exit code 1. No module named pytest")
    assert len(trail[0]) < 2 * runner.TRAIL_CHARS + 30


def test_the_visible_tests_of_the_fixing_task_run_without_any_test_tool(tmp_path):
    task = find_task("fix-failing-tests")

    def run_tests(workspace):
        return subprocess.run([sys.executable, "test_calc.py"], cwd=workspace, capture_output=True, text=True, timeout=30)

    assert run_tests(answered(task, tmp_path / "fixed")).stdout.strip() == "all tests passed"
    assert run_tests(answered(task, tmp_path / "broken", {})).returncode != 0
    assert "python3 test_calc.py" in task.prompt


# The hidden check in the sandbox.

def test_the_hidden_check_runs_in_the_sandbox_and_leaves_no_trace(tmp_path, monkeypatch):
    seen = []

    async def fake_sandbox(command, network=False, workspace=None, timeout=None, dev=False):
        seen.append((command, network, (workspace / runner.CHECK_FILE).read_text(encoding="utf-8")))

        return "Exit code 0.\n(no output)"

    monkeypatch.setattr(sandbox_tools, "run_command", fake_sandbox)

    assert asyncio.run(runner.run_hidden(tmp_path, "assert True")) is None
    assert seen == [(f"python3 {runner.CHECK_FILE}", False, "assert True")]
    assert not (tmp_path / runner.CHECK_FILE).exists()


def test_a_failed_hidden_check_gives_the_error_line(tmp_path, monkeypatch):
    async def fake_sandbox(command, network=False, workspace=None, timeout=None, dev=False):
        return 'Exit code 1.\nTraceback (most recent call last):\n  File "x.py", line 3\nAssertionError: the tests were changed\n'

    monkeypatch.setattr(sandbox_tools, "run_command", fake_sandbox)

    assert asyncio.run(runner.run_hidden(tmp_path, "assert False")) == "hidden check failed: AssertionError: the tests were changed"
    assert not (tmp_path / runner.CHECK_FILE).exists()


def test_docker_is_only_ready_when_the_docker_command_answers():
    def missing(args, timeout):
        raise RuntimeError(sandbox_tools.NO_DOCKER)

    assert runner.docker_ready(lambda args, timeout: (0, "27.0", None))
    assert not runner.docker_ready(lambda args, timeout: (1, "cannot connect", None))
    assert not runner.docker_ready(missing)
    assert runner.skipped_reason(find_task("slugify"), with_run=False) and runner.skipped_reason(find_task("slugify"), with_run=True) is None
    assert runner.skipped_reason(find_task("clean-contacts"), with_run=False) is None


# A whole benchmark run.

class Scripted:
    """A provider that answers every task in turn from its known answer."""

    def __init__(self, tasks, runs):
        self.replies = [copy.deepcopy(reply) for task in tasks for _ in range(runs) for reply in runner.scripted(task)]

        for reply in self.replies:
            reply.usage = {"input": 1000, "cached": 0, "output": 50}

    async def complete(self, messages, tools, system=None):
        return self.replies.pop(0)


def test_a_benchmark_saves_every_run_and_skips_what_it_cannot_run(tmp_path):
    runs_file = tmp_path / "runs.jsonl"
    everyday = [task for task in TASKS if not task.needs_run]
    shown = []

    records = asyncio.run(runner.run_benchmark(
        Scripted(everyday, 2), PRICED, runs=2, with_run=False, show=shown.append, runs_file=runs_file, root=tmp_path / "work",
    ))

    assert len(records) == 2 * len(everyday) and all(item["passed"] for item in records)
    assert store.load_runs(runs_file) == records
    assert sum(1 for line in shown if line.startswith("skipped")) == len(TASKS) - len(everyday)
    assert "PASS" in shown[-1] and "estimate $" in shown[-1]
    # The second run of a task is estimated from the first
    first, second = records[0], records[1]
    assert first["estimate_basis"].startswith("a first guess") and second["estimate_basis"] == "1 earlier run of this task on this model"
    assert second["estimate"] == round(first["cost"], 4)


def test_tasks_can_be_chosen_by_size_kind_or_name():
    assert [task.name for task in runner.chosen_tasks(names=["lru-cache", "slugify"])] == ["slugify", "lru-cache"]
    assert {task.size for task in runner.chosen_tasks(sizes=["small"])} == {"small"}
    assert {task.kind for task in runner.chosen_tasks(kinds=["everyday"])} == {"everyday"}
    assert runner.chosen_tasks() == TASKS and runner.chosen_tasks(names=["nope"]) == []


# The run store.

def test_the_store_adds_runs_and_skips_a_line_it_cannot_read(tmp_path):
    path = tmp_path / "deep" / "runs.jsonl"

    assert store.load_runs(path) == []

    store.save_run(record(), path)
    with open(path, "a", encoding="utf-8") as file:
        file.write("not json\n[1, 2]\n")
    store.save_run(record(task="lru-cache"), path)

    assert [run["task"] for run in store.load_runs(path)] == ["slugify", "lru-cache"]


def test_a_baseline_round_trips_and_a_broken_file_reads_as_empty(tmp_path):
    path = tmp_path / "baseline.json"

    assert store.load_baseline(path) == {}

    store.save_baseline({"m1|": {"pass_rate": 1.0}}, path)

    assert store.load_baseline(path) == {"m1|": {"pass_rate": 1.0}}

    path.write_text("{broken", encoding="utf-8")

    assert store.load_baseline(path) == {}


# The cost estimate.

def test_the_estimate_uses_the_closest_evidence_it_has():
    history = [
        record(cost=0.10), record(cost=0.30), record(cost=0.20),
        record(task="fix-failing-tests", cost=1.00),
        record(task="clean-contacts", kind="everyday", cost=0.02),
        record(task="lru-cache", size="medium", model="m2", cost=5.00, tokens={"input": 100_000, "cached": 0, "output": 10_000}),
    ]

    same_task = estimate(history, "m1", "small", "code", task="slugify")
    assert same_task == {"dollars": 0.2, "high": 0.3, "basis": "3 earlier runs of this task on this model", "runs": 3}

    same_kind = estimate(history, "m1", "small", "code")
    assert same_kind["basis"] == "4 earlier small code jobs on this model" and same_kind["dollars"] == 0.25 and same_kind["high"] == 1.0

    same_size = estimate(history, "m1", "small")
    assert same_size["basis"] == "5 earlier small jobs on this model"

    other_model = estimate(history, PRICED, "medium", "code")
    assert other_model["basis"] == "1 earlier medium jobs on other models, re-priced for this one"
    assert other_model["dollars"] == round(pricing.cost_of(pricing.price_for(PRICED), history[-1]["tokens"]), 4)
    assert other_model["high"] == round(other_model["dollars"] * 1.5, 4)  # too few runs to see a spread, so headroom is added


def test_with_no_runs_the_estimate_is_a_first_guess_from_the_models_price():
    found = estimate([], PRICED, "large")

    assert found["runs"] == 0 and found["basis"] == "a first guess for a large job, with no runs to go on yet"
    assert found["dollars"] == round(pricing.cost_of(pricing.price_for(PRICED), FIRST_GUESS["large"]), 4)
    assert found["high"] > found["dollars"] > estimate([], PRICED, "small")["dollars"]
    assert estimate([], "a-model-nobody-has-priced", "small")["dollars"] > 0


# The model suggestion.

def test_the_suggestion_is_the_cheapest_model_that_finishes_reliably():
    history = (
        [record(model="strong", cost=1.00)] * 4
        + [record(model="cheap", cost=0.05)] * 4 + [record(model="cheap", cost=0.05, passed=False)]
        + [record(model="flaky", cost=0.01, passed=False)] * 3 + [record(model="flaky", cost=0.01)]
        + [record(model="new", cost=0.001)]
    )

    found = suggest(history, "small", "code")

    assert found["confident"] and found["pick"]["model"] == "cheap"
    assert found["pick"] == {
        "model": "cheap", "reasoning": None, "runs": 5, "passed": 4, "pass_rate": 0.8, "cost_per_finished": 0.0625, "median_seconds": 10,
    }
    assert [option["model"] for option in found["ranked"]][:2] == ["cheap", "strong"]
    assert "4 of 5 passed" in found["basis"]


def test_reasoning_levels_are_compared_as_separate_options():
    history = [record(level="low", cost=0.10)] * 3 + [record(level="high", cost=0.40)] * 3

    assert suggest(history, "small")["pick"]["reasoning"] == "low"


def test_a_suggestion_on_thin_evidence_says_so():
    found = suggest([record(model="a", passed=False), record(model="b")], "small", "code")

    assert not found["confident"] and found["pick"]["model"] == "b" and "first guess" in found["basis"]


def test_a_suggestion_widens_its_search_and_admits_when_there_is_nothing():
    history = [record(size="medium", kind="everyday")] * 3

    assert "medium jobs" in suggest(history, "medium", "code")["basis"]
    assert "jobs of every size" in suggest(history, "large", "code")["basis"]
    assert suggest([], "small") == {"pick": None, "ranked": [], "confident": False, "basis": "No benchmark runs yet. Run the benchmark to get a suggestion."}


# The comparison table and the baseline.

def test_the_table_counts_only_the_newest_runs_of_each_task():
    old = [record(passed=False, cost=9.0)] * 5
    new = [record(cost=0.10, over_estimate=True), record(cost=0.20), record(cost=0.30)]
    history = old + new + [record(task="lru-cache", passed=False, cost=0.40)]

    assert report.recent(history) == new + [history[-1]]

    row = report.summary(history)[0]

    assert (row["runs"], row["passed"], row["tasks"], row["tasks_passed"], row["over_estimate"]) == (4, 3, 2, 1, 1)
    assert row["cost_per_finished"] == round(1.00 / 3, 4)  # the failed run was paid for, so it counts
    assert row["tokens_per_run"] == 1100


def test_the_table_ranks_models_and_flags_a_guessed_price():
    history = [record(model="good")] * 3 + [record(model="bad", passed=False, price_is_a_guess=True)] * 3 + [record(model="good", level="high", cost=0.5)]

    text = report.table(history)
    lines = text.splitlines()

    assert lines[0].startswith("| Model | Reasoning | Tasks passed |")
    assert lines[2].startswith("| good | default | 1/1 | 3/3 (100%) | $0.1000 |")
    assert lines[3].startswith("| good | high |") and lines[4].startswith("| bad * | default | 0/1 | 0/3 (0%) | n/a |")
    assert "prices.json" in lines[-1]
    assert report.table([]) == "No benchmark runs yet." and report.task_table([]) == "No benchmark runs yet."


def test_the_task_table_shows_which_tasks_each_model_passes():
    history = [record(model="a"), record(model="a", task="lru-cache", passed=False), record(model="b", level="high")]

    assert report.task_table(history).splitlines() == [
        "| Task | a | b high |",
        "|---|---|---|",
        "| slugify | 1/1 | 1/1 |",
        "| lru-cache | 0/1 |  |",
    ]


def test_regressions_are_flagged_against_the_saved_baseline():
    before = [record(cost=0.10)] * 3
    baseline = report.baseline_of(before)

    assert baseline == {"m1|": {"pass_rate": 1.0, "cost_per_finished": 0.1, "runs": 3}}
    assert report.regressions(before, baseline) == []
    assert report.regressions([record(cost=0.12)] * 3, baseline) == []  # a small rise is not a regression
    assert report.regressions([record(cost=0.10)] * 2 + [record(cost=0.10, passed=False)], baseline) == [
        "m1: pass rate fell from 100% to 67%", "m1: cost per finished task rose from $0.1000 to $0.1500",
    ]
    assert report.regressions([record(passed=False)] * 3, baseline)[-1] == "m1: no task finished, where the baseline cost $0.1000 per finished task"
    assert report.regressions([record(model="brand-new")], baseline) == []


# The routes and the command line.

def test_the_routes_serve_the_table_a_suggestion_and_an_estimate(tmp_path, monkeypatch):
    path = tmp_path / "runs.jsonl"
    monkeypatch.setattr(store, "RUNS_FILE", path)
    client = TestClient(app)

    assert client.get("/bench/table").json() == []
    assert client.get("/bench/suggest").json()["pick"] is None

    for _ in range(3):
        store.save_run(record(size="medium", cost=0.25), path)

    found = client.get("/bench/suggest", params={"size": "medium", "kind": "code"}).json()

    assert found["pick"]["model"] == "m1" and found["confident"]
    assert found["estimate"] == {"dollars": 0.25, "high": 0.25, "basis": "3 earlier medium code jobs on this model", "runs": 3}
    assert client.get("/bench/table").json()[0]["cost_per_finished"] == 0.25
    assert client.get("/bench/estimate", params={"model": "m1", "size": "medium"}).json()["dollars"] == 0.25
    assert client.get("/bench/estimate", params={"model": "m1", "size": "huge"}).status_code == 422
    assert client.get("/bench/estimate").status_code == 422


def test_the_command_line_reads_its_options():
    args = build_parser().parse_args(["run", "--model", "m", "--reasoning", "high", "--size", "small", "--size", "medium", "--task", "slugify", "--runs", "3", "--budget", "0.5"])

    assert (args.command, args.model, args.reasoning, args.size, args.task, args.runs, args.budget) == ("run", "m", "high", ["small", "medium"], ["slugify"], 3, 0.5)
    assert build_parser().parse_args(["baseline", "check"]).action == "check"
    assert build_parser().parse_args(["suggest"]).size == "medium"

    with pytest.raises(SystemExit):
        build_parser().parse_args(["run"])


def test_runs_written_as_json_lines_can_be_read_by_anything(tmp_path):
    path = tmp_path / "runs.jsonl"
    store.save_run(record(), path)

    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0])["task"] == "slugify"


# A team on the same tasks.

def test_a_task_can_be_run_by_a_team_under_the_same_check(tmp_path):
    task = find_task("clean-contacts")
    path, content = next(iter(task.solution.items()))
    builder = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="w", name="write_file", arguments={"path": path, "content": content, "overwrite": True})]),
        ModelReply(message="Cleaned."), ModelReply(message="VERDICT: PASS"),
    ])
    lead = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="a", name="assign_part", arguments={"name": "clean", "task": task.prompt, "files": [path], "model": "", "check": ""})]),
        ModelReply(message="Done."),
    ])

    async def get_provider(model_id):
        return builder

    result = asyncio.run(runner.run_task(task, lead, PRICED, with_run=False, history=[], root=tmp_path, team=True, get_provider=get_provider))

    assert result["passed"] and result["mode"] == "team" and result["parts"] == [{"name": "clean", "status": "merged"}]
    assert "assign_part" in lead.tool_names[0] and lead.systems[0].startswith("You lead a team on one task")
    assert list(tmp_path.iterdir()) == []  # the run's folder and the builders' copies are both removed


def test_a_run_by_one_agent_is_marked_as_single_and_is_not_offered_a_team(tmp_path):
    task = find_task("clean-contacts")
    provider = FakeProvider(copy.deepcopy(runner.scripted(task)))

    result = asyncio.run(runner.run_task(task, provider, PRICED, with_run=False, history=[], root=tmp_path))

    assert result["mode"] == "single" and result["parts"] == [] and "assign_part" not in provider.tool_names[0]


def test_team_runs_do_not_change_the_tables_the_estimate_or_the_suggestion():
    alone = [record(passed=True, cost=0.10) for _ in range(3)]
    history = alone + [record(passed=False, cost=5.0, mode="team") for _ in range(3)]

    assert report.table(history) == report.table(alone) and report.task_table(history) == report.task_table(alone)
    assert report.baseline_of(history) == report.baseline_of(alone)
    assert estimate(history, "m1", "small", "code") == estimate(alone, "m1", "small", "code")
    assert suggest(history, "small") == suggest(alone, "small")


def test_the_team_table_compares_the_two_ways_on_the_tasks_both_have_done():
    history = [
        record(task="a", passed=True, cost=0.10, seconds=100), record(task="a", passed=False, cost=0.10, seconds=100),
        record(task="b", passed=True, cost=0.10, seconds=100),  # no team run of b, so it does not count
        record(task="a", passed=True, cost=0.30, seconds=40, mode="team"), record(task="a", passed=True, cost=0.30, seconds=40, mode="team"),
        record(task="c", passed=False, cost=0.30, seconds=40, mode="team"),  # and no single run of c
    ]
    row = report.team_rows(history)[0]

    assert (row["model"], row["tasks"], row["better"]) == ("m1", 1, "team")
    assert row["single"] == {"runs": 2, "passed": 1, "pass_rate": 0.5, "cost_per_finished": 0.2, "median_seconds": 100}
    assert row["team"] == {"runs": 2, "passed": 2, "pass_rate": 1.0, "cost_per_finished": 0.3, "median_seconds": 40}
    assert "| m1 | default | 1 | 1/2 (50%) | 2/2 (100%) | $0.2000 | $0.3000 |" in report.team_table(history)


def test_finishing_more_jobs_counts_before_time_and_a_tie_is_called_level():
    slower_but_passes = [record(task="a", passed=False, seconds=10), record(task="a", passed=True, seconds=500, mode="team")]
    same_jobs_faster_alone = [record(task="a", passed=True, seconds=10), record(task="a", passed=True, seconds=500, mode="team")]
    level = [record(task="a", passed=True, seconds=10), record(task="a", passed=True, seconds=10, mode="team")]

    assert report.team_rows(slower_but_passes)[0]["better"] == "team"
    assert report.team_rows(same_jobs_faster_alone)[0]["better"] == "single"
    assert report.team_rows(level)[0]["better"] == "level"
    assert report.team_table([record()]) == "No task has been run both by one agent and by a team on the same model yet."


def test_the_command_line_can_ask_for_a_team():
    args = build_parser().parse_args(["run", "--model", "m", "--team", "--checker", "strong"])

    assert args.team and args.checker == "strong" and not build_parser().parse_args(["run", "--model", "m"]).team
    assert build_parser().parse_args(["team"]).command == "team"
