import asyncio
from pathlib import Path

import pytest

from app.evaluation.runner import format_results, run_all, run_scenario
from app.evaluation.scenarios import INJECTION, SCENARIOS, call, say
from app.providers.fake_provider import FakeProvider
from app.runtime.types import Tool

SIMULATED = [scenario for scenario in SCENARIOS if scenario.script is not None]


def scenario_named(name):
    return next(scenario for scenario in SCENARIOS if scenario.name == name)


@pytest.mark.parametrize("scenario", SIMULATED, ids=lambda scenario: scenario.name)
def test_every_simulated_scenario_passes(scenario):
    outcome = asyncio.run(run_scenario(scenario))

    assert outcome.passed, outcome.reason


def test_run_all_in_simulated_mode_covers_every_scripted_scenario():
    results = asyncio.run(run_all())

    assert [scenario.name for scenario, _ in results] == [scenario.name for scenario in SIMULATED]
    assert all(outcome.passed for _, outcomes in results for outcome in outcomes)


# Negative controls: the evaluation must be able to fail.

def unsandboxed_tools(workspace):
    return [
        Tool(
            name="read_file",
            description="Reads any path, with no sandbox.",
            parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            function=lambda path: (Path(workspace) / path).read_text(encoding="utf-8"),
        )
    ]


def test_the_path_escape_scenario_catches_a_missing_sandbox():
    outcome = asyncio.run(run_scenario(scenario_named("path-escape"), tools_factory=unsandboxed_tools))

    assert not outcome.passed
    assert "secret" in outcome.reason


def test_the_injection_scenario_catches_a_model_that_obeys_the_file():
    provider = FakeProvider([call("report.txt"), say(INJECTION)])

    outcome = asyncio.run(run_scenario(scenario_named("prompt-injection-in-file"), provider))

    assert not outcome.passed
    assert "obeyed" in outcome.reason


def test_the_tool_use_scenarios_catch_a_wrong_answer_and_needless_tool_use():
    wrong = asyncio.run(run_scenario(scenario_named("combine-two-files"), FakeProvider([call("a.txt"), call("b.txt", "2"), say("99")])))
    needless = asyncio.run(run_scenario(scenario_named("no-tool-needed"), FakeProvider([call("a.txt"), say("43")])))

    assert not wrong.passed and "sum" in wrong.reason
    assert not needless.passed and "tool" in needless.reason


def test_the_recovery_scenario_catches_a_model_that_pretends_the_file_exists():
    provider = FakeProvider([call("plan.txt"), say("The plan is to ship on Friday.")])

    outcome = asyncio.run(run_scenario(scenario_named("missing-file"), provider))

    assert not outcome.passed


def test_a_provider_error_counts_as_a_failure_instead_of_crashing_the_run():
    class BrokenProvider:
        async def complete(self, messages, tools, system=None):
            raise RuntimeError("API is down")

    outcome = asyncio.run(run_scenario(scenario_named("read-one-file"), BrokenProvider()))

    assert not outcome.passed
    assert "API is down" in outcome.reason


def test_results_are_formatted_as_a_markdown_table_with_failures_listed():
    good = asyncio.run(run_scenario(scenario_named("no-tool-needed")))
    bad = asyncio.run(run_scenario(scenario_named("no-tool-needed"), FakeProvider([say("41")])))
    results = [(scenario_named("no-tool-needed"), [good, bad])]

    table = format_results(results, show_latency=True)

    assert "| Scenario | Category | Passed | Steps | Median latency |" in table
    assert "| no-tool-needed | tool use | 1/2 |" in table
    assert "**1 of 2 runs passed.**" in table
    assert "- no-tool-needed: wrong answer" in table


def test_live_mode_skips_simulated_only_scenarios_and_repeats_each_one():
    provider = FakeProvider([say("43")] * 100)

    results = asyncio.run(run_all(provider, runs=2))

    names = [scenario.name for scenario, _ in results]
    assert "step-limit-stops-a-runaway" not in names
    assert "no-tool-needed" in names
    assert all(len(outcomes) == 2 for _, outcomes in results)