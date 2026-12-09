from dataclasses import dataclass


@dataclass(frozen=True)
class Permissions:
    allowed_tools: frozenset | None = None

    def filter(self, tools):
        if self.allowed_tools is None:
            return list(tools)

        return [tool for tool in tools if (tool.permission or tool.name) in self.allowed_tools]

    def check(self, tool_name):
        if self.allowed_tools is None or tool_name in self.allowed_tools:
            return None

        return f"the {tool_name} tool is not enabled for this agent"
