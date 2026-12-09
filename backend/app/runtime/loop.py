import asyncio
import time
from dataclasses import dataclass, field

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


async def run_loop(
    provider,
    messages,
    tools,
    max_steps=8,
    system=None,
    model_timeout=MODEL_TIMEOUT_SECONDS,
    tool_timeout=TOOL_TIMEOUT_SECONDS,
):
    tool_map = {tool.name: tool for tool in tools}
    steps = []
    trace = []
    image = None

    for _ in range(max_steps):
        started = time.perf_counter()
        try:
            reply = await asyncio.wait_for(provider.complete(messages, tools, system), model_timeout)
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

        for call in reply.tool_calls:
            tool = tool_map.get(call.name)
            started = time.perf_counter()
            ok = True

            if tool is None:
                result = f"Error: unknown tool {call.name}"
                ok = False
            else:
                try:
                    result = str(await asyncio.wait_for(
                        asyncio.to_thread(tool.function, **call.arguments),
                        tool_timeout,
                    ))
                except asyncio.TimeoutError:
                    result = f"Error: tool {call.name} timed out after {tool_timeout:g} seconds"
                    ok = False
                except Exception as e:
                    result = f"Error: {e}"
                    ok = False

            trace.append({"kind": "tool", "name": call.name, "seconds": time.perf_counter() - started, "ok": ok})
            steps.append({"tool": call.name, "arguments": call.arguments, "result": result})
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

    return AgentResult(
        text="Stopped: the agent reached its step limit.",
        image=image,
        steps=steps,
        stopped_early=True,
        stop_reason="step_limit",
        trace=trace,
    )