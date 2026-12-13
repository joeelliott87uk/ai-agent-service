"""Workflows: a structure the owner writes and an agent follows. The work is split into named phases, done in order.
The agent is given one phase's instructions at a time and ends a phase by calling complete_phase, which is the only
thing that moves the run on, so a phase can never be skipped. A phase can have a gate: the owner's approval, or a
command that must succeed. The phase a run has reached is saved, so a run that is paused carries on in the right place."""
import asyncio

from app.runtime.loop import PHASE_MARK  # how a phase's instructions begin. Old output that carries it is never shortened
from app.runtime.types import Tool
from app.tools import sandbox_tools

GATES = ("none", "approval", "command")
TOOL_NAME = "complete_phase"
REOPEN_TOOL = "reopen_phase"
PROPOSE_TOOL = "propose_workflow"
MAX_PHASES = 20
GATES = ("none", "approval", "command")
MAX_NUDGES = 2  # how many times a run that stops in the middle of a workflow is told to carry on
CHECK_SECONDS = 600


def snapshot(workflow):
    """What a run keeps of its workflow: a plain copy, so editing the workflow later cannot change a run in progress."""
    return {
        "name": workflow.name, "scope": workflow.scope or None, "phases": [dict(phase) for phase in workflow.phases],
        "max_changed_lines": workflow.max_changed_lines or None,
    }


def checked(name, scope, phases, max_changed_lines=None):
    """A workflow an agent has proposed, tidied into the shape a run keeps, or the reason it cannot be used.
    Returns (workflow, None) or (None, why not)."""
    name = (name or "").strip()[:80]

    if not name:
        return None, "the workflow needs a name"

    if not isinstance(phases, list) or not 1 <= len(phases) <= MAX_PHASES:
        return None, f"a workflow has between 1 and {MAX_PHASES} phases"

    tidy = []

    for number, phase in enumerate(phases, 1):
        if not isinstance(phase, dict):
            return None, f"phase {number} is not a phase"

        title, instructions = (phase.get("name") or "").strip()[:80], (phase.get("instructions") or "").strip()[:4000]
        gate, command = (phase.get("gate") or "none").strip().lower(), (phase.get("command") or "").strip()[:2000]

        if not title or not instructions:
            return None, f"phase {number} needs a name and instructions"

        if gate not in GATES:
            return None, f"the gate of phase {number} must be one of: {', '.join(GATES)}"

        if gate == "command" and not command:
            return None, f"phase {number} has a command gate but no command to run"

        tidy.append({"name": title, "instructions": instructions, "gate": gate, "command": command if gate == "command" else None})

    if len({phase["name"].lower() for phase in tidy}) != len(tidy):
        return None, "every phase needs a different name"

    limit = int(max_changed_lines) if max_changed_lines else None

    if limit is not None and not 1 <= limit <= 100_000:
        return None, "the change limit must be between 1 and 100000 lines, or 0 for none"

    return {"name": name, "scope": (scope or "").strip()[:2000] or None, "phases": tidy, "max_changed_lines": limit}, None


def proposal_tool(adopt):
    """Lets an agent that was given no workflow propose one for the job in hand. The user sees every phase and gate and
    decides. Once approved the job follows it exactly as it would a workflow the user had written: one phase at a time,
    with no way to skip a check or an approval. adopt(workflow) puts it in force and returns the WorkflowRun."""

    def propose(name, scope, phases, max_changed_lines=0, assumptions=None):
        workflow, problem = checked(name, scope, phases, max_changed_lines)

        if problem:
            return f"Error: {problem}. Nothing was approved. Correct it and propose again."

        run = adopt(workflow)

        return (
            f"Approved. This job now follows the workflow \"{run.name}\": {' > '.join(phase['name'] for phase in run.phases)}. "
            f"Work on one phase at a time and call {TOOL_NAME} when a phase is done. You cannot skip a phase, a check or an approval.\n\n{run.brief()}"
        )

    return Tool(
        name=PROPOSE_TOOL,
        description=(
            "Propose a workflow for this job, for the user to approve before you build anything. Use it at the start of a job with several stages: "
            "read what you were given first, then lay the work out as phases, each with what it must achieve. Put an approval gate after any phase whose "
            "result the user should see before you go on, such as a plan, a design, or a first sample before many more are made. Use a command gate "
            "where a command can prove the phase is done, such as a test run. Once approved you must follow it: one phase at a time, in order. "
            "If you are settling something the brief left open that changes the whole result, put it in assumptions, so the user can correct you before any work is done. "
            "Not for a small job you can simply do."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "A short name for the workflow."},
                "scope": {"type": "string", "description": "What the job may and may not touch, in a sentence or two. Empty for none."},
                "phases": {
                    "type": "array",
                    "description": f"The phases in order, at most {MAX_PHASES}.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "A short name, different from every other phase."},
                            "instructions": {"type": "string", "description": "What this phase must achieve and what it must not start yet."},
                            "gate": {"type": "string", "enum": list(GATES), "description": "What must happen before the next phase: none, the user's approval, or a command that must succeed."},
                            "command": {"type": "string", "description": "For a command gate, the command that must exit with code 0. Empty otherwise."},
                        },
                        "required": ["name", "instructions", "gate", "command"],
                        "additionalProperties": False,
                    },
                },
                "max_changed_lines": {"type": "integer", "description": "The most lines the whole job may add and remove, or 0 for no limit."},
                "assumptions": {
                    "type": "array", "items": {"type": "string"},
                    "description": (
                        "What you are assuming that would change the whole result if it is wrong, one short sentence each: for example who the work is for, "
                        "or that it is to be a draft for review and not finished and ready to use. The user reads these before approving. Empty when the brief leaves nothing like that open."
                    ),
                },
            },
            "required": ["name", "scope", "phases", "max_changed_lines", "assumptions"],
            "additionalProperties": False,
        },
        function=propose,
        needs_approval=True,  # a workflow only comes into force when the user says yes to it
    )


class WorkflowRun:
    def __init__(self, workflow, phase=0, save=None, workspace=None, run_command=sandbox_tools.run_command, changed_lines=None):
        self.limit = workflow.get("max_changed_lines") or None  # the most lines the job may change, or None for no limit
        self.changed_lines = changed_lines  # tells how many it has changed so far
        self.name = workflow["name"]
        self.scope = workflow.get("scope")
        self.phases = workflow["phases"]
        self.phase = min(max(phase, 0), len(self.phases))
        self.save = save
        self.workspace = workspace
        self.run_command = run_command
        self.reopened = 0  # how many times this run has stepped back to an earlier phase

    @property
    def finished(self):
        return self.phase >= len(self.phases)

    @property
    def current(self):
        return None if self.finished else self.phases[self.phase]

    def state(self):
        return {
            "name": self.name, "phase": self.phase, "phases": len(self.phases), "finished": self.finished,
            "current": None if self.finished else self.current["name"],
            "names": [phase["name"] for phase in self.phases],
            "max_changed_lines": self.limit,
        }

    def system_block(self):
        """The part that never changes during a run, so it sits at the start of every request and stays in the provider's cache."""
        names = "\n".join(f"{number}. {phase['name']}" for number, phase in enumerate(self.phases, 1))
        scope = f"\nScope, which applies in every phase: {self.scope}\n" if self.scope else ""

        if self.limit:
            scope += f"\nThe whole job may add and remove at most {self.limit} lines in total. Make the smallest change that does it.\n"

        return (
            f'You are following a workflow the user wrote, called "{self.name}". Its phases, in order:\n{names}\n{scope}\n'
            "Work on one phase at a time. You are given a phase's instructions when it starts. Do only that phase's work, "
            f"and when it is finished call {TOOL_NAME} with the phase's name and a short summary of what you did. "
            "That is the only way to move on: do not start a later phase early, and do not give your final answer until every phase is complete."
            + (
                f" If the work shows that an earlier phase was wrong, for example the build proves the plan cannot work, do not carry on regardless "
                f"and do not quietly work around it: call {REOPEN_TOOL} with that phase's name and the reason, and do it again."
                if len(self.phases) > 1 else ""
            )
        )

    def brief(self):
        """The instructions for the phase in hand."""
        if self.finished:
            return "Every phase of the workflow is complete. Give the user your final report now."

        phase = self.current
        gate = {
            "approval": " The user must approve this phase before the next one starts.",
            "command": f" Before the next phase starts, this check must succeed: {phase.get('command')}",
        }.get(phase.get("gate"), "")

        return f"{PHASE_MARK}{self.phase + 1} of {len(self.phases)}: {phase['name']}]\n{phase['instructions']}{gate}"

    def nudge(self):
        return f"The workflow is not finished. You are in phase {self.phase + 1} of {len(self.phases)}, {self.current['name']}. Carry on with it, and call {TOOL_NAME} when it is done."

    def needs_approval(self, arguments):
        return not self.finished and self.current.get("gate") == "approval" and arguments.get("phase") == self.current["name"]

    async def complete(self, phase, summary):
        if self.finished:
            return "Every phase is already complete. Give the user your final report."

        current = self.current

        if phase != current["name"]:
            return f"Error: the phase in hand is \"{current['name']}\", not \"{phase}\". Finish that one first."

        if self.limit and self.changed_lines is not None:
            size = await asyncio.to_thread(self.changed_lines)

            if size is not None and size > self.limit:
                return (
                    f"This job has changed {size} lines, which is over the limit of {self.limit} the user set, so the phase is not complete. "
                    "Undo the changes the task does not need (revert_to_checkpoint can take files back) and call "
                    f"{TOOL_NAME} again. If the task cannot be done within the limit, stop and tell the user why."
                )

        if current.get("gate") == "command":
            output = await self.run_command(current["command"], workspace=self.workspace, timeout=CHECK_SECONDS, dev=True)

            if not output.startswith("Exit code 0."):
                return f"The check for this phase failed, so it is not complete. Fix the problem and call {TOOL_NAME} again.\n$ {current['command']}\n{output}"

        self.phase += 1

        if self.save is not None:
            self.save(self.phase)

        return f"Phase \"{current['name']}\" is complete.\n\n{self.brief()}"

    async def reopen(self, phase, reason):
        """Steps back to an earlier phase. Nothing is skipped on the way forward again: every check and every approval
        between that phase and this one applies a second time, so a plan that changes is approved again."""
        names = [each["name"] for each in self.phases]

        if phase not in names:
            return f"Error: there is no phase called \"{phase}\". The phases are: {', '.join(names)}."

        target = names.index(phase)

        if target >= self.phase:
            return f"Error: \"{phase}\" is not an earlier phase. " + ("It is the phase in hand." if target == self.phase else f"Finish the phase in hand and call {TOOL_NAME}.")

        if not (reason or "").strip():
            return "Error: say why the phase has to be done again."

        self.phase = target
        self.reopened += 1

        if self.save is not None:
            self.save(self.phase)

        return (
            f"Phase \"{phase}\" is open again, because: {reason.strip()}\n"
            f"Do it again in the light of that. Every check and approval from here on applies again.\n\n{self.brief()}"
        )

    def tools(self):
        """What an agent following the workflow is given: the way forward, and, where there is an earlier phase to go back to, the way back."""
        if len(self.phases) < 2:
            return [self.tool()]

        return [self.tool(), Tool(
            name=REOPEN_TOOL,
            description=(
                "Go back to an earlier phase of the workflow, when the work has shown that it was wrong: for example the build proves the plan cannot work. "
                "You do that phase again, and every check and approval after it applies again. Not for a small correction you can simply make in the phase in hand."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "phase": {"type": "string", "description": "The name of the earlier phase to do again."},
                    "reason": {"type": "string", "description": "What you found that makes it necessary, in a sentence or two. The user sees this."},
                },
                "required": ["phase", "reason"],
                "additionalProperties": False,
            },
            function=self.reopen,
        )]

    def tool(self):
        return Tool(
            name=TOOL_NAME,
            description=(
                "Say that the workflow phase you are working on is finished. If the phase has a check it is run now, and if it needs "
                "the user's approval they are asked. You are then given the next phase's instructions."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "phase": {"type": "string", "description": "The name of the phase you have finished."},
                    "summary": {"type": "string", "description": "One or two sentences on what you did in it."},
                },
                "required": ["phase", "summary"],
                "additionalProperties": False,
            },
            function=self.complete,
            timeout=sandbox_tools.PULL_TIMEOUT_SECONDS + CHECK_SECONDS + 60,
            needs_approval=self.needs_approval,
        )
