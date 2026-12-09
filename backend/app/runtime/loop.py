from dataclasses import dataclass, field


@dataclass
class AgentResult:
    text: str | None
    image: str | None = None
    steps: list = field(default_factory=list)
    stopped_early: bool = False


async def run_loop(provider, messages, tools, max_steps=8, system=None):
    tool_map = {tool.name: tool for tool in tools}
    steps = []
    image = None

    for _ in range(max_steps):
        reply = await provider.complete(messages, tools, system)
        messages.append({
            "role": "assistant",
            "content": reply.message,
            "tool_calls": reply.tool_calls,
            "raw": reply.raw,
        })

        if reply.image:
            image = reply.image

        if not reply.tool_calls:
            return AgentResult(text=reply.message, image=image, steps=steps)

        for call in reply.tool_calls:
            tool = tool_map.get(call.name)
            if tool is None:
                result = f"Error: unknown tool {call.name}"
            else:
                try:
                    result = str(tool.function(**call.arguments))
                except Exception as e:
                    result = f"Error: {e}"

            steps.append({"tool": call.name, "arguments": call.arguments, "result": result})
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

    return AgentResult(text="Stopped: the agent reached its step limit.", image=image, steps=steps, stopped_early=True)