import asyncio

from app.providers.fake_provider import FakeProvider
from app.runtime import loop
from app.runtime.loop import INTERRUPTED_TEXT, SPEND_CHECK, batches, run_loop
from app.runtime.pricing import Budget
from app.runtime.runs import Run
from app.runtime.types import ModelReply, Tool, ToolCall
from app.tools.catalog import SIDE_BY_SIDE, build_tools


class Room:
    """Counts how many calls are inside at once, and can hold them all until enough have arrived."""

    def __init__(self, wait_for=0):
        self.inside = 0
        self.peak = 0
        self.order = []
        self.wait_for = wait_for
        self.full = asyncio.Event()

    async def enter(self, label):
        self.inside += 1
        self.peak = max(self.peak, self.inside)
        self.order.append(label)

        if self.inside >= self.wait_for:
            self.full.set()

        try:
            if self.wait_for:
                await asyncio.wait_for(self.full.wait(), 2)  # calls run one by one would wait here for ever, so the test fails fast

            await asyncio.sleep(0)
        finally:
            self.inside -= 1

        return f"{label} done"


def tool(name, room, parallel):
    async def function(label):
        return await room.enter(label)

    return Tool(
        name=name, description="A test tool.", function=function, parallel=parallel,
        parameters={"type": "object", "properties": {"label": {"type": "string"}}, "required": ["label"], "additionalProperties": False},
    )


def calls(*pairs):
    return ModelReply(tool_calls=[ToolCall(id=str(n), name=name, arguments={"label": label}) for n, (name, label) in enumerate(pairs, 1)])


def go(provider, tools, **options):
    messages = [{"role": "user", "content": "hello"}]

    return asyncio.run(run_loop(provider, messages, tools, **options)), messages


def test_calls_next_to_each_other_that_only_look_make_one_group():
    room = Room()
    tools = {t.name: t for t in (tool("look", room, True), tool("change", room, False))}
    reply = calls(("look", "a"), ("look", "b"), ("change", "c"), ("look", "d"), ("nothing", "e"), ("look", "f"), ("look", "g"))

    assert [[call.arguments["label"] for call in group] for group in batches(reply.tool_calls, tools)] == [["a", "b"], ["c"], ["d"], ["e"], ["f", "g"]]


def test_calls_that_only_look_run_at_the_same_time_and_answer_in_the_order_asked():
    room = Room(wait_for=3)
    provider = FakeProvider([calls(("look", "a"), ("look", "b"), ("look", "c")), ModelReply(message="Read all three.")])

    result, messages = go(provider, [tool("look", room, True)])

    assert room.peak == 3 and result.text == "Read all three."
    assert [step["result"] for step in result.steps] == ["a done", "b done", "c done"]
    assert [(m["tool_call_id"], m["content"]) for m in messages if m["role"] == "tool"] == [("1", "a done"), ("2", "b done"), ("3", "c done")]
    assert len(provider.calls) == 2  # three reads cost one turn, not three


def test_calls_that_change_things_still_run_one_at_a_time_in_order():
    room = Room()
    provider = FakeProvider([calls(("change", "a"), ("change", "b"), ("look", "c"), ("change", "d")), ModelReply(message="ok")])

    result, _ = go(provider, [tool("look", room, True), tool("change", room, False)])

    assert room.peak == 1 and room.order == ["a", "b", "c", "d"] and len(result.steps) == 4


def test_one_call_failing_does_not_take_the_others_with_it():
    room = Room(wait_for=2)

    async def broken(label):
        raise RuntimeError("the disk is full")

    bad = Tool(name="bad", description="Breaks.", function=broken, parallel=True, parameters=tool("x", room, True).parameters)
    provider = FakeProvider([calls(("look", "a"), ("bad", "b"), ("look", "c")), ModelReply(message="ok")])

    result, _ = go(provider, [tool("look", room, True), bad])

    assert [step["result"] for step in result.steps] == ["a done", "Error: the disk is full", "c done"]
    assert [item["ok"] for item in result.trace if item["kind"] == "tool"] == [True, False, True]


def test_the_number_running_at_once_has_a_limit(monkeypatch):
    monkeypatch.setattr(loop, "PARALLEL_TOOL_CALLS", 2)
    room = Room()
    provider = FakeProvider([calls(*[("look", str(n)) for n in range(6)]), ModelReply(message="ok")])

    result, _ = go(provider, [tool("look", room, True)])

    assert room.peak == 2 and len(result.steps) == 6


def test_the_same_call_many_times_in_one_turn_is_cut_short():
    room = Room()
    provider = FakeProvider([calls(*[("look", "a")] * 4), ModelReply(message="ok")])

    result, _ = go(provider, [tool("look", room, True)])

    assert room.order == ["a", "a"] and [step["result"] == loop.REPEAT_TEXT for step in result.steps] == [False, False, True, True]


def test_stopping_cuts_off_every_call_that_is_running():
    async def work():
        stop = asyncio.Event()
        started = []

        async def slow(label):
            started.append(label)

            if len(started) == 2:
                stop.set()

            await asyncio.sleep(30)

        slow_tool = Tool(name="look", description="Slow.", function=slow, parallel=True, parameters=tool("x", Room(), True).parameters)
        provider = FakeProvider([calls(("look", "a"), ("look", "b"))])
        messages = [{"role": "user", "content": "hello"}]

        return await asyncio.wait_for(run_loop(provider, messages, [slow_tool], stop=stop), 5), messages

    result, messages = asyncio.run(work())

    assert result.stop_reason == "stopped" and [step["result"] for step in result.steps] == [INTERRUPTED_TEXT, INTERRUPTED_TEXT]
    assert len([m for m in messages if m["role"] == "tool"]) == 2  # every call the model made has an answer, so the run can be resumed


def test_the_tools_that_only_look_are_marked_and_the_ones_that_change_are_not(tmp_path):
    tools = {t.name: t for t in build_tools(FakeProvider([]), workspace=tmp_path, trusted=True)}

    assert tools["read_file"].parallel and tools["list_files"].parallel and tools["search_files"].parallel
    assert not tools["write_file"].parallel and not tools["edit_file"].parallel and not tools["run_command"].parallel
    assert {name for name, t in tools.items() if t.parallel} <= SIDE_BY_SIDE


def test_the_work_log_matches_each_result_to_its_own_call():
    run = Run()

    for path in ("a.py", "b.py"):
        run.record({"kind": "tool", "name": "read_file", "arguments": {"path": path}})

    assert run.steps == 2 and run.snapshot()["detail"] == "b.py"

    run.record({"kind": "result", "name": "read_file", "arguments": {"path": "b.py"}, "result": "Error: no such file"})

    assert [(e["detail"], e["status"]) for e in run.events] == [("a.py", "running"), ("b.py", "failed")]
    assert run.snapshot()["tool"] == "read_file" and run.snapshot()["detail"] == "a.py"  # the run line shows what is still going

    run.record({"kind": "result", "name": "read_file", "arguments": {"path": "a.py"}, "result": "print(1)"})

    assert [(e["detail"], e["status"]) for e in run.events] == [("a.py", "ok"), ("b.py", "failed")]
    assert run.steps == 2 and run.snapshot()["tool"] is None


def test_a_call_wrapped_around_other_calls_is_still_closed():
    run = Run()
    run.record({"kind": "tool", "name": "assign_part", "arguments": {"name": "cart"}})
    run.record({"kind": "tool", "name": "write_file", "arguments": {"path": "cart.py"}})
    run.record({"kind": "result", "name": "write_file", "arguments": {"path": "cart.py"}, "result": "Wrote cart.py"})
    run.record({"kind": "result", "name": "assign_part", "arguments": {"name": "cart"}, "result": "Part cart was built"})

    assert [(e["tool"], e["status"]) for e in run.events] == [("assign_part", "ok"), ("write_file", "ok")] and run.steps == 2


# Asking the owner as a job's spend grows.

def spending(answers, steps=4, every=1.0):
    """A job that spends 60 cents a step, with the owner asked each time it has spent another dollar."""
    budget = Budget("gpt-6.2-sol")
    budget.ask_every = every
    asked = []
    room = Room()

    class Costly(FakeProvider):
        async def complete(self, messages, tools, system=None):
            budget.add_extra("test", 0.6)

            return await super().complete(messages, tools, system)

    async def approve(tool, arguments):
        asked.append((tool, dict(arguments)))

        return answers.pop(0)

    provider = Costly([calls(("look", str(n))) for n in range(steps)] + [ModelReply(message="Done.")])
    result, _ = go(provider, [tool("look", room, True)], budget=budget, approve=approve)

    return result, asked, provider


def test_the_owner_is_asked_each_time_a_job_has_spent_the_amount_they_set():
    result, asked, provider = spending([True, True])

    assert result.text == "Done." and len(provider.calls) == 5
    assert asked == [
        (SPEND_CHECK, {"spent_so_far": "$1.20", "asked_every": "$1.00"}),  # after two steps of 60 cents
        (SPEND_CHECK, {"spent_so_far": "$2.40", "asked_every": "$1.00"}),  # and again a dollar and more later, not at every step
    ]


def test_a_no_stops_the_job_before_it_buys_anything_more():
    result, asked, provider = spending([False])

    assert result.stop_reason == "spend_check" and result.stopped_early and len(provider.calls) == 2  # the third request was never made
    assert result.text == "Stopped: the job had spent $1.20 and was not given the go-ahead to spend more. Its work is saved, so it can be resumed."


def test_a_job_is_never_asked_when_the_owner_has_not_set_an_amount():
    result, asked, _ = spending([], every=None)

    assert result.text == "Done." and asked == []

    result, asked, _ = spending([], every=0)

    assert result.text == "Done." and asked == []
