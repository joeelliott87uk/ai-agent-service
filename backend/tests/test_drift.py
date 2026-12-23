"""Drift tests. A long job is where an agent loses the plot: old output is cut down to save space, the conversation grows
past anything a person would read, and the rules given at the start are a hundred steps behind. These tests script a
job that long and check that, late in it, everything that keeps the agent on the plan is still in force."""
import asyncio

import pytest

from app.providers.fake_provider import FakeProvider
from app.runtime.agents import run_agent
from app.runtime import loop
from app.runtime.loop import KEEP_RECENT, PHASE_MARK, SHRINK_ABOVE
from app.runtime.pricing import Budget
from app.runtime.swarm import DEFAULTS, Swarm
from app.runtime.swarm import TOOL_NAME as RECRUIT
from app.runtime.types import STALE, ModelReply, ToolCall
from app.runtime.workflows import TOOL_NAME, WorkflowRun

MODEL = "gpt-6.2-sol"
LONG = 60  # reads in the build phase, enough to fill the small context these tests allow several times over
ROLL = 60_000  # the size at which a conversation is rolled over here, about sixteen of the reads
RULES = "Build the feature in small steps. " + "Keep every function under twenty lines and never touch the billing module. " * 40
SHIP = {"name": "Ship it", "scope": "Only files under app/.", "max_changed_lines": 200, "phases": [
    {"name": "Plan", "instructions": "Write the plan to plan.md.", "gate": "none", "command": None},
    {"name": "Build", "instructions": RULES, "gate": "command", "command": "python3 test_app.py"},
    {"name": "Report", "instructions": "Tell the user what was built.", "gate": "none", "command": None},
]}


class Recording(FakeProvider):
    """A scripted model that also writes down exactly what it was sent each time, since the conversation it is handed is changed later."""

    def __init__(self, replies):
        super().__init__(replies)
        self.sent = []  # for every request: the text of each message, as it was at that moment
        self.stale = []  # and which replies were marked as having reasoning that cannot be sent back

    async def complete(self, messages, tools, system=None):
        self.sent.append([m["content"] or "" for m in messages])
        self.stale.append([bool(m.get(STALE)) for m in messages])

        return await super().complete(messages, tools, system)


def call(name, call_id, **arguments):
    return ModelReply(tool_calls=[ToolCall(id=str(call_id), name=name, arguments=arguments)])


def done(phase, call_id):
    return call(TOOL_NAME, call_id, phase=phase, summary=f"{phase} is done.")


def reads(start=0, count=LONG):
    return [call("read_file", f"r{n}", path=f"app/part_{n}.py", start_line=0, end_line=0) for n in range(start, start + count)]


@pytest.fixture(autouse=True)
def small_context(monkeypatch):
    monkeypatch.setattr(loop, "ROLL_OVER_CHARS", ROLL)


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "app").mkdir()

    for part in range(LONG):
        (tmp_path / "app" / f"part_{part}.py").write_text("\n".join(f"value_{part}_{n} = {n}  # padding so the file is long" for n in range(80)), encoding="utf-8")

    return tmp_path


def job(workspace, replies, phase=0, changed=lambda: 10, check="Exit code 0.\nok", saved=None, kept=None, systems=None, **options):
    checks = []
    kept = [] if kept is None else kept

    async def run_command(command, workspace=None, timeout=None, dev=False):
        checks.append(command)

        return check

    flow = WorkflowRun(SHIP, phase, None if saved is None else saved.append, workspace, run_command, changed_lines=changed)
    provider = Recording(replies)
    provider.systems = provider.systems if systems is None else systems
    result = asyncio.run(run_agent(
        "Ship the cart feature.", provider=provider, system="Be precise.", allowed_tools=["read_file", "write_file"], workspace=workspace,
        trusted=True, workflow=flow, max_steps=len(replies) + 5, checkpoint=lambda messages: kept.append([dict(m) for m in messages]), **options,
    ))

    return result, provider, flow, kept, checks


def test_the_rules_are_at_the_start_of_every_request_however_long_the_job_runs(workspace):
    result, provider, flow, _, _ = job(workspace, [done("Plan", 1), *reads(), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")])

    assert result.text == "Shipped." and flow.finished and len(provider.systems) == LONG + 4
    assert len(set(provider.systems)) == 1  # word for word the same on the first request and the last, so it also stays cached
    assert "Only files under app/." in provider.systems[-1] and "at most 200 lines" in provider.systems[-1] and "1. Plan\n2. Build\n3. Report" in provider.systems[-1]


def test_the_phase_in_hand_is_still_whole_after_old_output_has_been_cut_many_times(workspace):
    _, provider, flow, _, _ = job(workspace, [done("Plan", 1), *reads(), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")])
    late = provider.calls[LONG + 1]  # what the model was sent for its last step of the build phase
    outputs = [m["content"] for m in late if m["role"] == "tool"]
    cut = [text for text in outputs if "older output w" in text]  # shortened, or after several roll-overs reduced to a line
    brief = next(text for text in outputs if f"{PHASE_MARK}2 of 3: Build]" in text)

    assert len(RULES) > SHRINK_ABOVE
    assert len(cut) >= LONG - 2 * KEEP_RECENT  # nearly everything it read has been cut down
    assert brief.endswith(f"{RULES} Before the next phase starts, this check must succeed: python3 test_app.py")  # the plan has not
    assert late[0]["content"] == f"Ship the cart feature.\n\n{PHASE_MARK}1 of 3: Plan]\nWrite the plan to plan.md."  # nor has the goal


def test_a_long_job_does_not_carry_everything_it_ever_read(workspace):
    result, provider, _, _, _ = job(workspace, [done("Plan", 1), *reads(), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")])
    size = [sum(len(text) for text in sent) for sent in provider.sent]
    whole = len((workspace / "app" / "part_0.py").read_text(encoding="utf-8"))

    assert all(f"value_{n}_79" in step["result"] for n, step in enumerate(s for s in result.steps if s["tool"] == "read_file"))  # every read was a real one
    assert whole * LONG > 3 * ROLL and max(size) < 1.2 * ROLL  # it read three contexts' worth, and never carried much more than the limit


def test_late_in_a_job_a_phase_still_cannot_be_skipped(workspace):
    result, _, flow, _, _ = job(workspace, [done("Plan", 1), *reads(), done("Report", 2), done("Build", 3), done("Report", 4), ModelReply(message="Shipped.")])
    answers = [step["result"] for step in result.steps if step["tool"] == TOOL_NAME]

    assert answers[1] == 'Error: the phase in hand is "Build", not "Report". Finish that one first.' and flow.finished


def test_late_in_a_job_the_check_and_the_change_limit_still_hold(workspace):
    sizes = iter([10, 4000])  # small when the plan was finished, far over the limit by the end of the build
    replies = [done("Plan", 1), *reads(), done("Build", 2), ModelReply(message="I think that is everything."), ModelReply(message="Still done."), ModelReply(message="Done.")]
    result, _, flow, _, checks = job(workspace, replies, changed=lambda: next(sizes))

    assert "over the limit of 200" in result.steps[-1]["result"] and checks == []  # the check is not even run on a job that is over its limit
    assert flow.state()["current"] == "Build" and not flow.finished  # and no amount of saying so moves it on

    result, _, flow, _, checks = job(workspace, [done("Plan", 1), *reads(), done("Build", 2), ModelReply(message="Done."), ModelReply(message="Done."), ModelReply(message="Done.")], check="Exit code 1.\nFAILED test_total")

    assert "The check for this phase failed" in result.steps[-1]["result"] and checks == ["python3 test_app.py"] and flow.state()["current"] == "Build"


def test_an_agent_that_stops_early_late_in_a_job_is_put_back_on_its_phase(workspace):
    replies = [done("Plan", 1), *reads(), ModelReply(message="All finished!"), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")]
    result, provider, flow, _, _ = job(workspace, replies)
    nudge = next(m["content"] for m in provider.calls[-1] if m["role"] == "user" and "The workflow is not finished" in m["content"])

    assert nudge.startswith("The workflow is not finished. You are in phase 2 of 3, Build.") and result.text == "Shipped." and flow.finished


def test_a_long_job_cut_off_and_resumed_is_still_on_the_same_plan(workspace):
    saved = []
    kept, systems = [], []

    with pytest.raises(IndexError):  # the script runs out part way through the build, as if the server had died there
        job(workspace, [done("Plan", 1), *reads(count=40)], saved=saved, kept=kept, systems=systems)

    resumed = [dict(m) for m in kept[-1]]

    flow = WorkflowRun(SHIP, saved[-1], None, workspace, None, changed_lines=lambda: 10)

    async def run_command(command, workspace=None, timeout=None, dev=False):
        return "Exit code 0.\nok"

    flow.run_command = run_command
    provider = FakeProvider([*reads(40, 20), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")])
    result = asyncio.run(run_agent(
        "ignored on a resume", provider=provider, system="Be precise.", allowed_tools=["read_file", "write_file"], workspace=workspace, trusted=True,
        workflow=flow, resume=resumed, max_steps=40,
    ))
    sent = provider.calls[0]

    assert saved == [1] and flow.finished and result.text == "Shipped."
    assert provider.systems[0] == systems[0]  # the same rules as before it was cut off
    assert sent[0]["content"].startswith("Ship the cart feature.") and any(f"{PHASE_MARK}2 of 3: Build]" in m["content"] and RULES in m["content"] for m in sent if m["role"] == "tool")


def test_a_helper_brought_in_late_is_told_the_scope_the_limit_and_the_phase_in_hand(workspace):
    helper = FakeProvider([ModelReply(message="Tests written.")])

    async def get_provider(model_id):
        return helper

    budget = Budget(MODEL)
    replies = [done("Plan", 1), *reads(), call(RECRUIT, "h", role="test writer", task="Write tests for app/cart.py.", model="", reasoning="", background=False), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")]
    checks = []

    async def run_command(command, workspace=None, timeout=None, dev=False):
        checks.append(command)

        return "Exit code 0.\nok"

    flow = WorkflowRun(SHIP, 0, None, workspace, run_command, changed_lines=lambda: 10)
    swarm = Swarm({**DEFAULTS, "confirm": False}, run_agent, "MacKenzie", MODEL, ["read_file", "write_file"], workspace, True, budget, workflow=flow, get_provider=get_provider)
    result = asyncio.run(run_agent(
        "Ship the cart feature.", provider=FakeProvider(replies), system="Be precise.", allowed_tools=["read_file", "write_file"], workspace=workspace,
        trusted=True, workflow=flow, swarm=swarm, budget=budget, max_steps=len(replies) + 5,
    ))

    told = helper.systems[0]

    assert result.text == "Shipped." and "Only files under app/." in told and "at most 200 lines" in told
    assert f"{PHASE_MARK}2 of 3: Build]" in told and RULES in told and "Write the plan to plan.md." not in told  # the phase in hand, not one that is over


# Nothing already sent is changed, except at a roll-over.

def rewrites(provider):
    """The requests in which something the model had already been sent came back different."""
    found = []

    for number in range(1, len(provider.sent)):
        before, now = provider.sent[number - 1], provider.sent[number]

        if now[:len(before)] != before:
            found.append(number)

    return found


def test_between_roll_overs_the_conversation_is_only_ever_added_to(workspace):
    result, provider, _, _, _ = job(workspace, [done("Plan", 1), *reads(), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")])
    changed = rewrites(provider)
    rolled = [entry for entry in result.trace if entry["kind"] == "roll_over"]

    assert 2 <= len(changed) <= 8 and len(changed) == len(rolled)  # sixty reads, and old messages were touched only a handful of times
    assert all(later - earlier >= 4 for earlier, later in zip(changed, changed[1:]))  # never at step after step
    assert changed[0] >= 14  # and not at all until the context had really filled up


def test_a_job_that_fits_in_the_context_is_never_changed_at_all(workspace):
    result, provider, _, _, _ = job(workspace, [done("Plan", 1), *reads(count=14), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")])

    assert rewrites(provider) == [] and not any(any(flags) for flags in provider.stale)  # so every reply keeps its reasoning, and the cache holds
    assert not [entry for entry in result.trace if entry["kind"] == "roll_over"]
    assert all("older output were removed" not in text for text in provider.sent[-1])  # fourteen reads, every one still whole


def test_reasoning_is_only_given_up_at_a_roll_over(workspace):
    _, provider, _, _, _ = job(workspace, [done("Plan", 1), *reads(), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")])
    changed = set(rewrites(provider))

    for number in range(1, len(provider.stale)):
        before, now = provider.stale[number - 1], provider.stale[number]

        if number not in changed:
            assert now[:len(before)] == before  # no reply loses its reasoning in a request where nothing was rewritten


def test_even_a_very_small_context_is_not_rewritten_at_every_step(workspace, monkeypatch):
    monkeypatch.setattr(loop, "ROLL_OVER_CHARS", 6_000)
    small = [call("read_file", f"s{n}", path="app/part_0.py", start_line=n + 1, end_line=n + 10) for n in range(40)]  # ten lines at a time
    result, provider, _, _, _ = job(workspace, [done("Plan", 1), *small, done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")])
    changed = rewrites(provider)

    assert result.text == "Shipped." and 2 <= len(changed) <= 14
    assert all(later - earlier >= 3 for earlier, later in zip(changed, changed[1:]))
    assert max(sum(len(text) for text in sent) for sent in provider.sent) < 2 * 6_000  # and it still stays inside its limit
    assert any("This older output was removed to save space. Use recall_output with step" in text for text in provider.sent[-1])


def test_a_tool_result_that_is_far_too_long_is_cut_once_as_it_arrives():
    huge = "a" * 30_000 + "MIDDLE" + "z" * 30_000
    short = loop.fitted(huge)

    assert len(short) < loop.MAX_RESULT_CHARS + 300 and short.startswith("a" * 100) and short.endswith("z" * 100) and "MIDDLE" not in short
    assert "characters in the middle were left out" in short and loop.fitted("small") == "small"


def test_the_roll_over_size_can_be_set_and_switched_off(workspace, monkeypatch):
    monkeypatch.setattr(loop, "ROLL_OVER_CHARS", 0)
    _, provider, _, _, _ = job(workspace, [done("Plan", 1), *reads(), done("Build", 2), done("Report", 3), ModelReply(message="Shipped.")])

    assert rewrites(provider) == []  # 0 means never: the whole job is carried, for a model with room for it
