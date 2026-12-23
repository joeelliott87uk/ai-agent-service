import asyncio
import json

import pytest

from app.providers.fake_provider import FakeProvider
from app.runtime import failures
from app.runtime.loop import fit, room_in, run_loop, size_of
from app.runtime.runs import Run
from app.runtime.types import ModelReply, Tool, ToolCall

ECHO = Tool(name="echo", description="Says it back.", parameters={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"], "additionalProperties": False}, function=lambda text: text)


class Unavailable(RuntimeError):
    status_code = 503


class Shaky(FakeProvider):
    """A model whose provider fails a number of times before it answers."""

    def __init__(self, fails, replies):
        super().__init__(replies)
        self.fails = fails

    async def complete(self, messages, tools, system=None):
        if self.fails:
            self.fails -= 1
            raise Unavailable("upstream down")

        return await super().complete(messages, tools, system)


class Small(FakeProvider):
    """A model whose provider says how much it takes at once."""

    def __init__(self, context, replies):
        super().__init__(replies)
        self.context = context


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(failures, "RETRY_DELAYS", (0, 0, 0))


def test_every_retry_of_a_failed_request_is_reported_as_it_happens():
    seen = []
    result = asyncio.run(run_loop(Shaky(2, [ModelReply(message="Here.")]), [{"role": "user", "content": "hi"}], [], progress=seen.append))

    assert result.text == "Here." and [event["kind"] for event in seen] == ["model", "waiting", "model", "waiting", "model"]
    assert seen[1] == {"kind": "waiting", "text": "The model provider is having problems (error 503).", "seconds": 0, "attempt": 1, "of": 3} and seen[3]["attempt"] == 2


def test_a_request_that_keeps_failing_pauses_the_run_after_saying_so_each_time():
    seen = []
    result = asyncio.run(run_loop(Shaky(9, []), [{"role": "user", "content": "hi"}], [], progress=seen.append))

    assert result.stop_reason == "paused" and [event["kind"] for event in seen].count("waiting") == 3


def test_the_page_is_told_why_a_run_is_waiting_and_for_how_long():
    run = Run()
    run.record({"kind": "model"})

    assert run.snapshot()["asked"] == 0 and "waiting" not in run.snapshot()

    run.record({"kind": "waiting", "text": "The model provider is having problems (error 503).", "seconds": 20, "attempt": 2, "of": 3})
    now = run.snapshot()

    assert now["waiting"]["reason"] == "The model provider is having problems (error 503)." and (now["waiting"]["attempt"], now["waiting"]["of"]) == (2, 3)
    assert 18 <= now["waiting"]["retry_in"] <= 20 and "asked" not in now
    assert now["events"][-1] == {"kind": "say", "text": "The model did not answer: The model provider is having problems (error 503). Trying again in 20 seconds (try 2 of 3)."}

    run.record({"kind": "model"})

    assert "waiting" not in run.snapshot()  # the wait is over once the model is asked again

    run.record({"kind": "tool", "name": "echo", "arguments": {"text": "a"}})

    assert "asked" not in run.snapshot()  # a tool is running, so it is not the model that is being waited for


def test_a_model_whose_provider_gives_no_size_is_left_alone():
    assert room_in(FakeProvider([]), "system", [ECHO]) is None


def test_the_room_for_conversation_is_what_the_model_takes_less_its_instructions_tools_and_reply():
    fixed = len("Be brief.") + len("echo") + len(ECHO.description) + len(json.dumps(ECHO.parameters))

    assert room_in(Small(1000, []), "Be brief.", [ECHO]) == 3200 - fixed  # four characters to a token, a fifth kept for the reply


def test_a_conversation_too_long_for_the_model_loses_its_oldest_turns_and_never_its_newest():
    old = [{"role": "user", "content": "a" * 3000}, {"role": "assistant", "content": "b" * 3000}, {"role": "user", "content": "c" * 3000}, {"role": "assistant", "content": "d" * 500}]
    messages = [*old, {"role": "user", "content": "The newest question"}]
    model = Small(1500, [ModelReply(message="Answered.")])
    result = asyncio.run(run_loop(model, messages, [ECHO], system="Be brief."))

    assert result.text == "Answered." and model.calls[0][-1]["content"] == "The newest question"
    assert model.calls[0][0]["role"] == "user" and size_of(model.calls[0]) <= room_in(model, "Be brief.", [ECHO])
    assert [message["content"][0] for message in model.calls[0][:-1]] == ["c", "d"]  # whole turns went, oldest first


def test_old_tool_output_is_shortened_before_any_turn_is_dropped():
    messages = [{"role": "user", "content": "Do the job"}]

    for step in range(12):
        call = ToolCall(id=f"c{step}", name="echo", arguments={"text": "x"})
        messages += [{"role": "assistant", "content": None, "tool_calls": [call]}, {"role": "tool", "tool_call_id": call.id, "content": "o" * 4000}]

    assert fit(messages, 30_000) and messages[0]["content"] == "Do the job" and len(messages) == 25


def test_a_job_that_cannot_fit_the_model_at_all_stops_at_once_and_says_so():
    seen = []
    model = Small(100, [])
    result = asyncio.run(run_loop(model, [{"role": "user", "content": "x" * 2000}], [ECHO], system="Be brief.", progress=seen.append))

    assert result.stop_reason == "too_big" and result.stopped_early and model.calls == [] and seen == []
    assert result.text.startswith("Stopped: this model takes about 100 tokens at once") and "Choose a model with more room" in result.text


@pytest.mark.parametrize("code, answer, kind, retry", [
    (503, {"error": {"code": 503, "message": "The model is overloaded. Please try again later.", "status": "UNAVAILABLE"}}, "unavailable", True),
    (429, {"error": {"code": 429, "message": "Resource has been exhausted", "status": "RESOURCE_EXHAUSTED"}}, "rate_limit", True),
    (500, {"error": {"code": 500, "message": "Internal error", "status": "INTERNAL"}}, "unavailable", True),
    (403, {"error": {"code": 403, "message": "API key not valid", "status": "PERMISSION_DENIED"}}, "auth", False),
])
def test_a_refusal_from_googles_library_is_understood_when_it_carries_no_response(code, answer, kind, retry):
    from google.genai import errors

    error = (errors.ServerError if code >= 500 else errors.ClientError)(code, answer, None)
    failure = failures.classify_failure(error)

    assert (failure.kind, failure.retry) == (kind, retry)


def test_a_busy_google_model_is_waited_for_instead_of_failing_the_run():
    from google.genai import errors

    class Busy(FakeProvider):
        fails = 2

        async def complete(self, messages, tools, system=None):
            if self.fails:
                self.fails -= 1
                raise errors.ServerError(503, {"error": {"code": 503, "message": "The model is overloaded.", "status": "UNAVAILABLE"}}, None)

            return await super().complete(messages, tools, system)

    seen = []
    result = asyncio.run(run_loop(Busy([ModelReply(message="Here.")]), [{"role": "user", "content": "hi"}], [], progress=seen.append))

    assert result.text == "Here." and [event["kind"] for event in seen] == ["model", "waiting", "model", "waiting", "model"]


def test_a_code_that_is_not_a_status_is_still_unknown():
    class Odd(RuntimeError):
        code = 7

    assert failures.classify_failure(Odd("something else")).kind == "unknown"


def test_a_command_that_ran_is_not_shown_as_a_failure_whatever_its_exit_code():
    run = Run()

    for result in ("Exit code 0.\nfound", "Exit code 1.\n(no output)", "Stopped: the command ran for more than 60 seconds and was killed.", "Error: Docker is not installed or not running."):
        run.record({"kind": "tool", "name": "run_command", "arguments": {"command": result[:12]}})
        run.record({"kind": "result", "name": "run_command", "arguments": {"command": result[:12]}, "result": result})

    assert [(event["status"], event["note"]) for event in run.events] == [("ok", None), ("exited", "exit 1"), ("failed", "stopped"), ("failed", None)]
