from functools import lru_cache

from app.providers.openai_provider import OpenAIProvider
from app.runtime import pricing
from app.runtime.loop import run_loop
from app.runtime.permissions import Permissions
from app.runtime.swarm import TOOL_NAME as SWARM_TOOL
from app.runtime.team import ASSIGN_TOOL, BOARD_TOOL, NOTE_TOOL
from app.runtime.workflows import MAX_NUDGES
from app.runtime.workflows import REOPEN_TOOL, TOOL_NAME as WORKFLOW_TOOL
from app.tools.catalog import build_tools

PERSONAS = {
    "female": "a woman (she/her)",
    "male": "a man (he/him)",
    "non-binary": "non-binary (they/them)",
}

DESCRIBE_PROMPT = (
    "This is the profile picture of a character. Describe how they look in two or three plain sentences "
    "(apparent age, hair, expression, clothing, background), written as a character profile. "
    "Do not mention that it is a picture or a photo."
)


@lru_cache
def default_provider():
    return OpenAIProvider()


def with_identity(system_prompt, name, gender, appearance=None):
    persona = PERSONAS.get(gender)

    if persona is None:
        return system_prompt

    lines = [
        f"Your name is {name}. Your persona is {persona}, "
        "so use those pronouns for yourself and stay consistent if you are asked."
    ]

    if appearance:
        lines.append(f"This is what you look like: {appearance}")

    return "\n".join(lines) + f"\n\n{system_prompt}"


AUTONOMOUS = (
    "You are in autonomous mode. The user has given you a goal and is not watching every step. "
    "Work through it with your tools until it is done, without asking permission for each small step. "
    "Actions that need the user's approval will ask them, so do not ask in advance. "
    "The user sees each tool call as it happens, so do not narrate routine steps. "
    "When several things you need do not depend on each other, such as reading several files or searching for several things, "
    "ask for them all in the same turn: they run at the same time, which is faster and cheaper than one per turn. "
    "Instead, when something fails or changes your plan, and every few steps otherwise, write one or two plain sentences "
    "in the same turn as your next tool call: what happened and what you are doing about it, or where you are against the goal. "
    "Keep a short PLAN.md in your workspace with the goal, what is done and what comes next, and update it as you go. Read it first if it exists. "
    "Older tool output is shortened to save space, so note anything you will need later in PLAN.md, and read the file or run the command again if you need the full text. "
    "When you make something for the user (a document, a report, an app), call share_file so they get a download link, and put the link in your final message: they cannot see your workspace. "
    "Your files are saved automatically before every step that changes them. If an edit or a command makes things worse, use list_checkpoints and revert_to_checkpoint rather than trying to undo it by hand. "
    "When you finish, say briefly what you did. If you are blocked or need a decision only the user can make, stop and ask one clear question."
)


def with_autonomy(system_prompt, autonomous):
    return f"{system_prompt}\n\n{AUTONOMOUS}" if autonomous else system_prompt


def with_notes(system_prompt, notes):
    return f"{system_prompt}\n\n{notes}" if notes else system_prompt


async def describe_appearance(provider, portrait):
    messages = [{"role": "user", "content": DESCRIBE_PROMPT, "images": [portrait]}]
    reply = await provider.complete(messages, [])
    budget = pricing.current_budget.get()

    if budget is not None:
        budget.add(reply.usage)  # looking at the headshot is a model request like any other, so it is on the run's bill

    return (reply.message or "").strip() or None


async def run_agent(
    message, history=None, provider=None, system=None, allowed_tools=None, notebook=None, images=None, portrait=None,
    approve=None, max_steps=None, deadline_seconds=None, progress=None, stop=None, checkin_every=None,
    workspace=None, trusted=False, checkpoint=None, resume=None, snapshots=None, budget=None, extra_tools=None, workflow=None, swarm=None, team=None,
):
    provider = provider or default_provider()

    if resume is not None:
        messages = resume
    else:
        messages = list(history or [])
        opening = f"{message}\n\n{workflow.brief()}" if workflow is not None else message
        messages.append({"role": "user", "content": opening, **({"images": images} if images else {})})

    helper_tools = allowed_tools  # a helper gets the tools its recruiter was given, and never the workflow's own

    if workflow is not None and allowed_tools is not None:
        allowed_tools = [*allowed_tools, WORKFLOW_TOOL, REOPEN_TOOL]  # following a workflow never depends on which tools an agent has

    recruiting = swarm is not None and swarm.may_recruit and (helper_tools is None or len(helper_tools) > 0)  # an agent with no tools has nothing to hand a helper

    leading = team is not None and team.may_assign and (helper_tools is None or len(helper_tools) > 0)

    if leading:
        team.allowed_tools = helper_tools
        allowed_tools = None if allowed_tools is None else [*allowed_tools, ASSIGN_TOOL, BOARD_TOOL, NOTE_TOOL]

    if recruiting:
        swarm.allowed_tools = helper_tools
        allowed_tools = None if allowed_tools is None else [*allowed_tools, SWARM_TOOL]

    permissions = Permissions(None if allowed_tools is None else frozenset(allowed_tools))

    tools = build_tools(provider, notebook, portrait, workspace, trusted)

    if snapshots is not None:
        tools = tools + snapshots.tools(ask=not trusted)

    tools = tools + list(extra_tools or [])

    if recruiting:
        tools = tools + [swarm.tool()]

    if leading:
        tools = tools + team.tools()

    if workflow is not None:
        tools = tools + workflow.tools()
        system = f"{system}\n\n{workflow.system_block()}" if system else workflow.system_block()

    limits = {"max_steps": max_steps} if max_steps else {}

    async def go():
        return await run_loop(
            provider, messages, tools, system=system, permissions=permissions, approve=approve,
            deadline_seconds=deadline_seconds, progress=progress, stop=stop, checkin_every=checkin_every, checkpoint=checkpoint,
            before_tool=snapshots.before if snapshots is not None else None, budget=budget, **limits,
        )

    result = await go()
    nudges = 0

    # A model sometimes answers as if it were done part way through a workflow. It is told where it is and carries on,
    # a couple of times at most, so a workflow is not left half done without anyone noticing
    while workflow is not None and not workflow.finished and not result.stopped_early and nudges < MAX_NUDGES:
        nudges += 1
        messages.append({"role": "user", "content": workflow.nudge()})
        more = await go()
        more.steps = result.steps + more.steps
        more.trace = result.trace + more.trace
        more.image = more.image or result.image
        result = more

    return result
