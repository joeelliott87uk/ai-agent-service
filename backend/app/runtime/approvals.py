import asyncio
import json
import uuid
from dataclasses import dataclass

from app.runtime.loop import env_int

APPROVAL_TIMEOUT_SECONDS = env_int("APPROVAL_TIMEOUT_SECONDS", 600)
PREVIEW_CHARS = 5_000
# Only these can be approved once for a whole run. Writing to GitHub never can: opening a pull request always asks.
REMEMBERABLE = {"run_command", "start_server", "download_repo"}


@dataclass
class Pending:
    id: str
    agent_id: uuid.UUID
    tool: str
    arguments: dict
    answer: asyncio.Future
    remember: bool = False


def describe(item):
    if isinstance(item, dict) and "path" in item and "content" in item:
        return f"{item['path']}\n{'-' * 20}\n{item['content']}"

    return json.dumps(item, ensure_ascii=False, indent=2) if isinstance(item, (dict, list)) else str(item)


def grant_key(tool, arguments):
    """What an approval for the rest of the run covers. A command with internet access and one without are separate."""
    if tool == "run_command":
        return "run_command:net" if (arguments or {}).get("network") else "run_command:off"

    return tool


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
        self.grants = {}

    def granted(self, agent_id, tool, arguments):
        held = self.grants.get(agent_id, ())
        key = grant_key(tool, arguments)

        # Permission to use the internet already covers a command that does not
        return key in held or (key == "run_command:off" and "run_command:net" in held)

    def forget(self, agent_id):
        """Takes back every approval given for the rest of a run, when the run ends."""
        self.grants.pop(agent_id, None)

    async def ask(self, agent_id, tool, arguments):
        if self.granted(agent_id, tool, arguments):
            return True

        item = Pending(str(uuid.uuid4()), agent_id, tool, arguments, asyncio.get_running_loop().create_future())
        self.items[item.id] = item

        try:
            approved = await asyncio.wait_for(item.answer, self.timeout)

            if approved and item.remember and tool in REMEMBERABLE:
                self.grants.setdefault(agent_id, set()).add(grant_key(tool, arguments))

            return approved
        except asyncio.TimeoutError:
            return False
        finally:
            self.items.pop(item.id, None)

    def pending(self, agent_id):
        return [
            {
                "id": item.id, "tool": item.tool, "can_remember": item.tool in REMEMBERABLE,
                "arguments": {key: preview(value) for key, value in item.arguments.items()},
            }
            for item in self.items.values()
            if item.agent_id == agent_id and not item.answer.done()
        ]

    def deny_agent(self, agent_id):
        """Says no to everything this agent is waiting on, so stopping it does not leave a card hanging."""
        for item in list(self.items.values()):
            if item.agent_id == agent_id and not item.answer.done():
                item.answer.set_result(False)

    def decide(self, approval_id, approved, remember=False):
        item = self.items.get(approval_id)

        if item is None or item.answer.done():
            return False

        item.remember = bool(remember)
        item.answer.set_result(approved)

        return True


approvals = Approvals()