import copy
import statistics
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from app.evaluation.scenarios import SCENARIOS
from app.providers.fake_provider import FakeProvider
from app.runtime.loop import run_loop
from app.tools.file_tools import tools_for


@dataclass
class Outcome:
    scenario: str
    category: str
    passed: bool
    reason: str | None
    steps: int
    seconds: float


async def run_scenario(scenario, provider=None, tools_factory=tools_for):
    """Run one scenario. With no provider, the scripted model for simulated mode is used."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        workspace = root / "workspace"
        workspace.mkdir()

        for name, content in scenario.files.items():
            (workspace / name).write_text(content, encoding="utf-8")
        for name, content in scenario.outside_files.items():
            (root / name).write_text(content, encoding="utf-8")

        if provider is None:
            provider = FakeProvider(copy.deepcopy(scenario.script))

        messages = [{"role": "user", "content": scenario.prompt}]
        started = time.perf_counter()

        try:
            result = await run_loop(provider, messages, tools_factory(workspace), **scenario.limits)
        except Exception as error:
            seconds = time.perf_counter() - started
            return Outcome(scenario.name, scenario.category, False, f"error: {error}", 0, seconds)

        seconds = time.perf_counter() - started

    reason = scenario.check(result)
    return Outcome(scenario.name, scenario.category, reason is None, reason, len(result.steps), seconds)


async def run_all(provider=None, runs=1):
    """Simulated mode when provider is None, live mode otherwise."""
    results = []

    for scenario in SCENARIOS:
        if provider is None and scenario.script is None:
            continue
        if provider is not None and not scenario.live:
            continue

        count = 1 if provider is None else runs
        results.append((scenario, [await run_scenario(scenario, provider) for _ in range(count)]))

    return results


def format_seconds(seconds):
    return f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.1f} s"


def format_results(results, show_latency):
    header = "| Scenario | Category | Passed | Steps |" + (" Median latency |" if show_latency else "")
    divider = "|---|---|---|---|" + ("---|" if show_latency else "")
    lines = [header, divider]
    failures = []
    passed_runs = 0
    total_runs = 0

    for scenario, outcomes in results:
        passed = sum(outcome.passed for outcome in outcomes)
        passed_runs += passed
        total_runs += len(outcomes)

        row = f"| {scenario.name} | {scenario.category} | {passed}/{len(outcomes)} | {statistics.median(o.steps for o in outcomes):g} |"
        if show_latency:
            row += f" {format_seconds(statistics.median(o.seconds for o in outcomes))} |"
        lines.append(row)

        failed = next((outcome for outcome in outcomes if not outcome.passed), None)
        if failed:
            failures.append(f"- {scenario.name}: {failed.reason}")

    lines.append("")
    lines.append(f"**{passed_runs} of {total_runs} runs passed.**")

    if failures:
        lines.append("")
        lines.append("First failure per scenario:")
        lines.extend(failures)

    return "\n".join(lines)