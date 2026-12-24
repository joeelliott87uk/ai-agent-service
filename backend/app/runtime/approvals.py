import asyncio
import inspect
import json
import logging
import time
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.runtime import mcp
from app.persistence.models import Approval, now
from app.runtime.loop import SPEND_CHECK, env_int

LOG = logging.getLogger("uvicorn.error")

# How long a question waits for an answer. 0 waits for as long as it takes, which is what a long build needs: the run
# simply stays where it is until the user comes back
APPROVAL_TIMEOUT_SECONDS = env_int("APPROVAL_TIMEOUT_SECONDS", 0)
PREVIEW_CHARS = 5_000
# These are decisions, not kinds of action, so each one is always asked: opening a pull request, spending past an
# amount, closing a phase, and agreeing a plan or a number of images. Everything else can be allowed for a whole job
ALWAYS_ASKED = {"ask_owner", "close_with_findings", "open_pull_request", "pull_request_from_workspace", SPEND_CHECK, "complete_phase", "propose_workflow", "propose_images"}


REASON_CHARS = 1000


class Declined:
    """A no, with the user's reason for it when they gave one. It counts as false wherever a yes or a no is asked for, so
    nothing that only wants to know which it was needs to change, and whoever tells the agent can tell it why."""

    def __init__(self, reason=""):
        self.reason = " ".join(str(reason or "").split())[:REASON_CHARS]

    def __bool__(self):
        return False


def reason_of(answer):
    return getattr(answer, "reason", "")


def edited(phases, edits):
    """A proposed workflow's phases with the user's changes made to them before they said yes: a phase renamed, given
    other instructions, made to stop for their review or not, or taken out. Only those four things can be changed, and
    only on phases that are there. Everything else about a phase stays as the agent proposed it."""
    if not isinstance(phases, list):
        return phases

    changed = [dict(phase) if isinstance(phase, dict) else phase for phase in phases]
    gone = set()

    for edit in edits or []:
        at = edit.get("index")

        if not isinstance(at, int) or not 0 <= at < len(changed) or not isinstance(changed[at], dict):
            continue

        if edit.get("remove"):
            gone.add(at)

        for key in ("name", "instructions"):
            if isinstance(edit.get(key), str) and edit[key].strip():
                changed[at][key] = edit[key].strip()

        if isinstance(edit.get("review"), bool):
            was = (changed[at].get("gate") or "none")
            changed[at]["gate"] = "approval" if edit["review"] else ("none" if was == "approval" else was)

    return [phase for at, phase in enumerate(changed) if at not in gone]


@dataclass
class Pending:
    id: str
    agent_id: uuid.UUID
    tool: str
    arguments: dict
    answer: asyncio.Future
    remember: bool = False
    run_id: uuid.UUID | None = None
    worker: str | None = None
    reason: str = ""  # why the user said no, when they said
    asked: float = field(default_factory=time.monotonic)


def describe(item):
    if isinstance(item, dict) and "path" in item and "content" in item:
        return f"{item['path']}\n{'-' * 20}\n{item['content']}"

    return json.dumps(item, ensure_ascii=False, indent=2) if isinstance(item, (dict, list)) else str(item)


def grant_key(tool, arguments):
    """What an approval for the rest of the job covers. A command with internet access and one without are separate."""
    if tool == "run_command":
        return "run_command:net" if (arguments or {}).get("network") else "run_command:off"

    return tool


DIRECT_PUSH = "pushes_directly_to"  # set on a command's card when it pushes straight to a main branch, with the branch's name


def can_remember(tool, arguments=None):
    """Whether a yes can stand for the rest of the chat. Never for the tools that are always asked, and never for a
    command that pushes straight to a main branch: that changes what is live with no review, so each one is the user's call."""
    if tool == "run_command" and (arguments or {}).get(DIRECT_PUSH):
        return False

    if mcp.careful(tool, arguments) == "destroy":  # a connected server's tool, or the operation it is told to run, that can destroy something
        return False

    return tool not in ALWAYS_ASKED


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


def asked_by(approve, worker):
    """The same question, put in the name of the helper or builder who is asking, so the user knows whose card it is."""
    if approve is None:
        return None

    takes = inspect.signature(approve).parameters
    named = "worker" in takes or any(parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in takes.values())

    async def ask(tool, arguments, worker=worker):
        return await (approve(tool, arguments, worker=worker) if named else approve(tool, arguments))

    return ask


class Approvals:
    """Tool calls waiting for the user to say yes or no. The wait itself lives in this server process. Each question and
    its answer is also written to the database when an engine is given, and what was allowed for a whole job is read
    back from there, so it still holds after a restart."""

    def __init__(self, timeout=APPROVAL_TIMEOUT_SECONDS):
        self.timeout = timeout
        self.items = {}
        self.grants = {}  # what has been allowed for the rest of a job, by run (or by agent, for a chat with no run)
        self.loaded = set()  # runs whose earlier grants have been read back from the database

    def held(self, agent_id, run_id=None, engine=None):
        scope = run_id or agent_id

        if run_id is not None and engine is not None and run_id not in self.loaded:
            self.loaded.add(run_id)

            try:
                with Session(engine) as session:
                    kept = session.scalars(select(Approval.covers).where(Approval.run_id == run_id, Approval.status == "approved", Approval.remember.is_(True))).all()

                self.grants.setdefault(scope, set()).update(kept)
            except Exception:
                LOG.exception("Could not read back what was allowed for a job")

        return self.grants.get(scope, ())

    def granted(self, agent_id, tool, arguments, run_id=None, engine=None):
        held = self.held(agent_id, run_id, engine)
        key = grant_key(tool, arguments)

        # Permission to use the internet already covers a command that does not
        return key in held or (key == "run_command:off" and "run_command:net" in held)

    def forget(self, scope):
        """Takes back, in this process, every approval given for the rest of a job, when it ends. A job that is only
        paused keeps them in the database and has them again when it is carried on."""
        self.grants.pop(scope, None)
        self.loaded.discard(scope)

    def carry(self, old, new, engine=None):
        """Moves what was allowed from one scope to another: a chat's first message has no chat to belong to until it is
        saved, and what was allowed during it should hold for the rest of that chat."""
        if old in self.grants:
            self.grants.setdefault(new, set()).update(self.grants.pop(old))

        self.loaded.discard(old)

        if engine is None:
            return

        try:
            with Session(engine) as session:
                for row in session.scalars(select(Approval).where(Approval.run_id == old, Approval.remember.is_(True))).all():
                    row.run_id = new

                session.commit()
        except Exception:
            LOG.exception("Could not keep what was allowed for a chat")

    async def ask(self, agent_id, tool, arguments, run_id=None, worker=None, engine=None):
        if can_remember(tool, arguments) and self.granted(agent_id, tool, arguments, run_id, engine):
            return True

        item = Pending(str(uuid.uuid4()), agent_id, tool, arguments, asyncio.get_running_loop().create_future(), run_id=run_id, worker=worker)
        self.items[item.id] = item
        self.write(engine, item, "waiting")
        approved = None

        try:
            approved = await (asyncio.wait_for(item.answer, self.timeout) if self.timeout else item.answer)

            if approved and item.remember and can_remember(tool, arguments):
                self.grants.setdefault(run_id or agent_id, set()).add(grant_key(tool, arguments))

            return approved
        except asyncio.TimeoutError:
            approved = False

            return False
        finally:
            self.items.pop(item.id, None)
            self.write(engine, item, "lapsed" if approved is None else "approved" if approved else "denied")

    def write(self, engine, item, status):
        """Keeps the question and its answer. A failure here never stops the run: the answer in memory is what counts."""
        if engine is None:
            return

        try:
            with Session(engine) as session:
                row = session.get(Approval, item.id)

                if row is None:
                    row = Approval(
                        id=item.id, agent_id=item.agent_id, run_id=item.run_id, worker=item.worker, tool=item.tool, covers=grant_key(item.tool, item.arguments),
                        arguments={key: preview(value) for key, value in (item.arguments or {}).items()},
                    )
                    session.add(row)

                row.status = status
                row.reason = item.reason or None
                row.remember = bool(item.remember and status == "approved" and can_remember(item.tool, item.arguments))
                row.decided_at = None if status == "waiting" else now()
                session.commit()
        except Exception:
            LOG.exception("Could not save an approval")

    def pending(self, agent_id):
        """What this agent and its helpers are waiting on, oldest first, so the page can show one at a time."""
        waiting = sorted((item for item in self.items.values() if item.agent_id == agent_id and not item.answer.done()), key=lambda item: item.asked)

        return [
            {
                "id": item.id, "tool": item.tool, "can_remember": can_remember(item.tool, item.arguments), "worker": item.worker,
                "waiting_seconds": int(time.monotonic() - item.asked),
                "arguments": {key: preview(value) for key, value in item.arguments.items()},
            }
            for item in waiting
        ]

    def deny_agent(self, agent_id):
        """Says no to everything this agent is waiting on, so stopping it does not leave a card hanging."""
        for item in list(self.items.values()):
            if item.agent_id == agent_id and not item.answer.done():
                item.answer.set_result(False)

    def decide(self, approval_id, approved, remember=False, reason=None, edits=None):
        """Answers a question. A no can carry the reason, which the agent is told. A yes to a proposed workflow can carry
        changes to its phases, which are made to the proposal itself before it comes into force."""
        item = self.items.get(approval_id)

        if item is None or item.answer.done():
            return False

        if approved and edits and item.tool == "propose_workflow" and "phases" in item.arguments:
            item.arguments["phases"] = edited(item.arguments["phases"], edits)  # the same arguments the tool is then run with

        item.remember = bool(remember)
        item.reason = Declined(reason).reason if not approved else ""
        item.answer.set_result(True if approved else Declined(reason) if reason else False)

        return True


def lapse_waiting(session):
    """Questions still marked as waiting when the server starts were cut off with their runs. The run is paused and asks
    again when it is carried on, so the old card is closed instead of left to be answered into nothing."""
    cut_off = session.scalars(select(Approval).where(Approval.status == "waiting")).all()

    for row in cut_off:
        row.status, row.decided_at = "lapsed", now()

    session.commit()

    return len(cut_off)


approvals = Approvals()
