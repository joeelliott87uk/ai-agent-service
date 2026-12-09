import asyncio
import inspect
import time
from dataclasses import dataclass, field

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from app.runtime.permissions import Permissions
from app.runtime.types import ToolResult

MODEL_TIMEOUT_SECONDS = 120
TOOL_TIMEOUT_SECONDS = 30


@dataclass
class AgentResult:
    text: str | None
    image: str | None = None
    steps: list = field(default_factory=list)
    stopped_early: bool = False
    stop_reason: str | None = None
    trace: list = field(default_factory=list)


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


def notify(progress, event):
    """Progress reporting must never be able to break a run."""
    if progress is None:
        return

    try:
        progress(event)
    except Exception:
        pass


async def refusal(approve, call):
    """None when the user approved the call, otherwise the reason it must not run."""
    if approve is None:
        return f"Error: {call.name} needs the user's approval, which is not available here."

    try:
        approved = await approve(call.name, call.arguments)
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
    should_stop=None,
):
    permissions = permissions or Permissions()
    tool_map = {tool.name: tool for tool in tools}
    offered = permissions.filter(tools)
    steps = []
    trace = []
    image = None

    deadline = time.monotonic() + deadline_seconds if deadline_seconds else None

    for _ in range(max_steps):
        if should_stop and should_stop():
            return AgentResult(
                text="Stopped: the run was stopped.", image=image, steps=steps,
                stopped_early=True, stop_reason="stopped", trace=trace,
            )

        if deadline and time.monotonic() > deadline:
            return AgentResult(
                text=f"Stopped: the run reached its time limit of {deadline_seconds / 60:g} minutes.", image=image, steps=steps,
                stopped_early=True, stop_reason="time_limit", trace=trace,
            )

        notify(progress, {"kind": "model"})
        started = time.perf_counter()
        try:
            reply = await asyncio.wait_for(provider.complete(messages, offered, system), model_timeout)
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
            elif reason := permissions.check(call.name):
                result = f"Error: permission denied: {reason}"
                ok = False
            elif problem := check_arguments(tool, call.arguments):
                result = f"Error: invalid arguments for {call.name}: {problem}"
                ok = False
            elif tool.needs_approval and (declined := await refusal(approve, call)):
                result = declined
                ok = False
            else:
                notify(progress, {"kind": "tool", "name": call.name, "arguments": call.arguments})
                started = time.perf_counter()
                limit = tool.timeout or tool_timeout
                try:
                    output = await asyncio.wait_for(execute(tool, call.arguments), limit)
                    if isinstance(output, ToolResult):
                        result = output.text
                        image = output.image or image
                        if output.look and output.image:
                            looked.append(output.image)
                    else:
                        result = str(output)
                except asyncio.TimeoutError:
                    result = f"Error: tool {call.name} timed out after {limit:g} seconds"
                    ok = False
                except Exception as e:
                    result = f"Error: {e}"
                    ok = False

            notify(progress, {"kind": "result", "name": call.name, "arguments": call.arguments, "result": result})
            trace.append({"kind": "tool", "name": call.name, "seconds": time.perf_counter() - started, "ok": ok})
            steps.append({"tool": call.name, "arguments": call.arguments, "result": result})
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

        if looked:
            messages.append({"role": "user", "content": "The screenshot you took is attached.", "images": looked})

    return AgentResult(
        text="Stopped: the agent reached its step limit.",
        image=image,
        steps=steps,
        stopped_early=True,
        stop_reason="step_limit",
        trace=trace,
    )