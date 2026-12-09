import asyncio
import inspect
import json
import os
import os
import time
from dataclasses import dataclass, field

from dotenv import load_dotenv
from dotenv import load_dotenv
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from app.runtime.permissions import Permissions
from app.runtime.types import ToolResult

load_dotenv()


def env_int(name, default):
    raw = os.getenv(name)
    if not raw:
        return default

    try:
        value = int(raw)
    except ValueError:
        return default

    return value if value > 0 else default


MODEL_TIMEOUT_SECONDS = env_int("MODEL_TIMEOUT_SECONDS", 300)
TOOL_TIMEOUT_SECONDS = env_int("TOOL_TIMEOUT_SECONDS", 60)
CLEANUP_SECONDS = 5
MAX_SAME_RESULT = 2

REPEAT_TEXT = (
    "Error: you have already made this exact call twice and got the same result both times. "
    "Do not repeat it: use what you already have, try something different, or tell the user you are stuck."
)
CHECKIN_TEXT = (
    "Check-in: in your next turn, along with your next tool call, write one or two plain sentences telling the user "
    "where you are against the goal and what you will do next. Do not stop to write it on its own."
)

STOPPED_TEXT = "Stopped: the run was stopped."
INTERRUPTED_TEXT = "Stopped: you stopped the run before this finished."


@dataclass
class AgentResult:
    text: str | None
    image: str | None = None
    steps: list = field(default_factory=list)
    stopped_early: bool = False
    stop_reason: str | None = None
    trace: list = field(default_factory=list)


class Stopped(Exception):
    """The user asked the run to stop while it was waiting on something."""


def check_arguments(tool, arguments):
    if not isinstance(arguments, dict):
        return f"arguments must be a JSON object, got {type(arguments).__name__}"

    error = best_match(Draft202012Validator(tool.parameters).iter_errors(arguments))
    if error is None:
        return None

    where = ".".join(str(part) for part in error.path)
    return f"{where}: {error.message}" if where else error.message


async def execute(tool, arguments):
    if inspect.iscoroutinefunction(tool.function):
        return await tool.function(**arguments)

    return await asyncio.to_thread(tool.function, **arguments)


async def interruptible(awaitable, stop):
    """Waits for the awaitable, but gives up the moment the user asks to stop.

    Giving up cancels it, so a model request is dropped and a command is killed
    rather than being left to finish, and be paid for, with nobody listening.
    """
    if stop is None:
        return await awaitable

    work = asyncio.ensure_future(awaitable)
    halt = asyncio.ensure_future(stop.wait())

    try:
        await asyncio.wait({work, halt}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        work.cancel()
        halt.cancel()
        raise

    halt.cancel()

    if work.done():
        return work.result()

    work.cancel()
    await asyncio.wait({work}, timeout=CLEANUP_SECONDS)

    raise Stopped


def approval_needed(tool, call):
    needs = tool.needs_approval

    return bool(needs(call.arguments)) if callable(needs) else bool(needs)


def call_key(call):
    return call.name, json.dumps(call.arguments, sort_keys=True, default=str)


def stuck(seen, call):
    """True when this exact call has already come back the same way more than once, so repeating it is going nowhere."""
    entry = seen.get(call_key(call))

    return entry is not None and entry[1] >= MAX_SAME_RESULT


def remember(seen, call, result):
    if result == REPEAT_TEXT:
        return

    key = call_key(call)
    last, count = seen.get(key, (None, 0))
    seen[key] = (result, count + 1 if result == last else 1)


def notify(progress, event):
    """Progress reporting must never be able to break a run."""
    if progress is None:
        return

    try:
        progress(event)
    except Exception:
        pass


async def refusal(approve, call, stop):
    """None when the user approved the call, otherwise the reason it must not run."""
    if approve is None:
        return f"Error: {call.name} needs the user's approval, which is not available here."

    try:
        approved = await interruptible(approve(call.name, call.arguments), stop)
    except Stopped:
        approved = False
    except Exception as error:
        return f"Error: could not ask the user to approve {call.name}: {error}"

    return None if approved else f"Error: the user did not approve this {call.name} call, so it was not run."


async def run_loop(
    provider,
    messages,
    tools,
    max_steps=25,
    system=None,
    model_timeout=MODEL_TIMEOUT_SECONDS,
    tool_timeout=TOOL_TIMEOUT_SECONDS,
    permissions=None,
    approve=None,
    deadline_seconds=None,
    progress=None,
    stop=None,
    checkin_every=None,
):
    permissions = permissions or Permissions()
    tool_map = {tool.name: tool for tool in tools}
    offered = permissions.filter(tools)
    steps = []
    trace = []
    image = None

    deadline = time.monotonic() + deadline_seconds if deadline_seconds else None
    seen = {}
    quiet = 0

    def stopped():
        return stop is not None and stop.is_set()

    def halted():
        return AgentResult(
            text=STOPPED_TEXT, image=image, steps=steps, stopped_early=True, stop_reason="stopped", trace=trace,
        )

    for _ in range(max_steps):
        if stopped():
            return halted()

        if deadline and time.monotonic() > deadline:
            return AgentResult(
                text=f"Stopped: the run reached its time limit of {deadline_seconds / 60:g} minutes.", image=image, steps=steps,
                stopped_early=True, stop_reason="time_limit", trace=trace,
            )

        notify(progress, {"kind": "model"})
        started = time.perf_counter()
        try:
            reply = await interruptible(asyncio.wait_for(provider.complete(messages, offered, system), model_timeout), stop)
        except Stopped:
            trace.append({"kind": "model", "seconds": time.perf_counter() - started, "ok": False})
            return halted()
        except asyncio.TimeoutError:
            trace.append({"kind": "model", "seconds": time.perf_counter() - started, "ok": False})
            return AgentResult(
                text=f"Stopped: the model did not respond within {model_timeout:g} seconds.",
                image=image,
                steps=steps,
                stopped_early=True,
                stop_reason="model_timeout",
                trace=trace,
            )
        trace.append({"kind": "model", "seconds": time.perf_counter() - started, "ok": True})

        messages.append({
            "role": "assistant",
            "content": reply.message,
            "tool_calls": reply.tool_calls,
            "raw": reply.raw,
        })

        if reply.image:
            image = reply.image

        if not reply.tool_calls:
            return AgentResult(text=reply.message, image=image, steps=steps, trace=trace)

        quiet = 0 if reply.message else quiet + 1

        if reply.message:
            notify(progress, {"kind": "say", "text": reply.message})

        looked = []

        for call in reply.tool_calls:
            tool = tool_map.get(call.name)
            started = time.perf_counter()
            ok = True

            if tool is None:
                result = f"Error: unknown tool {call.name}"
                ok = False
            elif reason := permissions.check(tool.permission or call.name):
                result = f"Error: permission denied: {reason}"
                ok = False
            elif problem := check_arguments(tool, call.arguments):
                result = f"Error: invalid arguments for {call.name}: {problem}"
                ok = False
            elif stuck(seen, call):
                result = REPEAT_TEXT
                ok = False
            elif approval_needed(tool, call) and (declined := await refusal(approve, call, stop)):
                result = declined
                ok = False
            else:
                notify(progress, {"kind": "tool", "name": call.name, "arguments": call.arguments})
                started = time.perf_counter()
                limit = tool.timeout or tool_timeout
                try:
                    output = await interruptible(asyncio.wait_for(execute(tool, call.arguments), limit), stop)
                    if isinstance(output, ToolResult):
                        result = output.text
                        image = output.image or image
                        if output.look and output.image:
                            looked.append(output.image)
                    else:
                        result = str(output)
                except Stopped:
                    result = INTERRUPTED_TEXT
                    ok = False
                except asyncio.TimeoutError:
                    result = f"Error: tool {call.name} timed out after {limit:g} seconds"
                    ok = False
                except Exception as e:
                    result = f"Error: {e}"
                    ok = False

            remember(seen, call, result)
            notify(progress, {"kind": "result", "name": call.name, "arguments": call.arguments, "result": result})
            trace.append({"kind": "tool", "name": call.name, "seconds": time.perf_counter() - started, "ok": ok})
            steps.append({"tool": call.name, "arguments": call.arguments, "result": result})
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

            if stopped():
                return halted()

        if looked:
            messages.append({"role": "user", "content": "The screenshot you took is attached.", "images": looked})

        if checkin_every and quiet >= checkin_every:
            messages.append({"role": "user", "content": CHECKIN_TEXT})
            quiet = 0

    return AgentResult(
        text="Stopped: the agent reached its step limit.",
        image=image,
        steps=steps,
        stopped_early=True,
        stop_reason="step_limit",
        trace=trace,
    )
