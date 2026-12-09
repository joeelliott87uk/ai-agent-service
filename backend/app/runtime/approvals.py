import asyncio
import json
import uuid
from dataclasses import dataclass

from app.runtime.loop import env_int

APPROVAL_TIMEOUT_SECONDS = env_int("APPROVAL_TIMEOUT_SECONDS", 600)
PREVIEW_CHARS = 5_000


@dataclass
class Pending:
    id: str
    agent_id: uuid.UUID
    tool: str
    arguments: dict
    answer: asyncio.Future


def describe(item):
    if isinstance(item, dict) and "path" in item and "content" in item:
        return f"{item['path']}\n{'-' * 20}\n{item['content']}"

    return json.dumps(item, ensure_ascii=False, indent=2) if isinstance(item, (dict, list)) else str(item)


def preview(value):
    if isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, list):
        text = "\n\n".join(describe(item) for item in value)
    else:
        text = value if isinstance(value, str) else describe(value)

    if len(text) <= PREVIEW_CHARS:
        return text

    return f"{text[:PREVIEW_CHARS]}… ({len(text) - PREVIEW_CHARS} more characters)"


class Approvals:
    """Tool calls waiting for the user to say yes or no. Kept in memory, so it covers one server process."""

    def __init__(self, timeout=APPROVAL_TIMEOUT_SECONDS):
        self.timeout = timeout
        self.items = {}

    async def ask(self, agent_id, tool, arguments):
        item = Pending(str(uuid.uuid4()), agent_id, tool, arguments, asyncio.get_running_loop().create_future())
        self.items[item.id] = item

        try:
            return await asyncio.wait_for(item.answer, self.timeout)
        except asyncio.TimeoutError:
            return False
        finally:
            self.items.pop(item.id, None)

    def pending(self, agent_id):
        return [
            {"id": item.id, "tool": item.tool, "arguments": {key: preview(value) for key, value in item.arguments.items()}}
            for item in self.items.values()
            if item.agent_id == agent_id and not item.answer.done()
        ]

    def deny_agent(self, agent_id):
        """Says no to everything this agent is waiting on, so stopping it does not leave a card hanging."""
        for item in list(self.items.values()):
            if item.agent_id == agent_id and not item.answer.done():
                item.answer.set_result(False)

    def decide(self, approval_id, approved):
        item = self.items.get(approval_id)

        if item is None or item.answer.done():
            return False

        item.answer.set_result(approved)

        return True


approvals = Approvals()
