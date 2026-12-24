from functools import lru_cache

from app.providers.openai_provider import OpenAIProvider
from app.runtime import pricing
from app.runtime.loop import TOLD_MARK, notify, run_loop, take
from app.runtime.permissions import Permissions
from app.runtime.swarm import REPORTS_TOOL
from app.runtime.swarm import TOOL_NAME as SWARM_TOOL
from app.runtime.team import ASSIGN_TOOL, BOARD_TOOL, NOTE_TOOL
from app.runtime.workflows import MAX_NUDGES
from app.runtime.types import forget_thinking
from app.runtime.workflows import PROPOSE_TOOL, REOPEN_TOOL, proposal_tool
from app.runtime.workflows import TOOL_NAME as WORKFLOW_TOOL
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
    "For a big job with several stages, such as building a whole site or app, call propose_workflow before you build anything, if you have that tool: "
    "lay the job out in phases, with an approval gate wherever the user should see the result before you go on, and follow it once it is approved. "
    "If the brief leaves open something that would change the whole result, such as who the work is for, or whether it must be finished and ready to use or is a draft to review, "
    "do not settle it silently: ask one clear question before you build, or list what you are assuming in propose_workflow so the user sees it when they approve. "
    "Unless told otherwise, deliver the finished thing, not a cautious preview of it. "
    "Build the simplest structure that meets the brief: no folder, file, dependency or build step the job does not need. "
    "A site of plain HTML, CSS and JavaScript must open correctly when its HTML file is double-clicked, so link its pages, styles, scripts and images with relative paths, unless the brief says it will only ever run on a server. "
    "Keep a short PLAN.md in your workspace with the goal, what is done and what comes next, and update it as you go. Read it first if it exists. "
    "Older tool output is shortened to save space, so note anything you will need later in PLAN.md, and read the file or run the command again if you need the full text. "
    "{handover} "
    "If you built pages or screens, look at every one of them yourself before you call the work done, at desktop width, at phone width and on a wide screen (width 2560), with screenshot_app if you have it: a script that passes is not the same as looking. "
    "If what you built has anything a person does on it (a form, a login, a button that changes something), do it yourself with use_app if you have it and read what it reports: a page that loads is not a flow that works, and an error in the page's console is a fault to fix. "
    "If you could not look, say so in your final message instead of saying the layout was checked. "
    "Tools you installed, caches, test scripts and scratch files are not part of the result. Keep them out of what you deliver, delete the ones you made when you finish, and name in your final message anything you left behind. "
    "Your files are saved automatically before every step that changes them. If an edit or a command makes things worse, use list_checkpoints and revert_to_checkpoint rather than trying to undo it by hand. "
    "When you finish, say briefly what you did. If you are blocked or need a decision only the user can make, stop and ask one clear question."
)


PANEL_TOOLS = ("write_doc", "read_doc")  # the panel beside the chat. Only an agent given them for a chat has them to use
SHARE = "When you make something for the user (a document, a report, an app), call share_file so they get a download link, and put the link in your final message: they cannot see your workspace."
IN_THEIR_FOLDER = (
    "You are working in a folder on the user's own computer, so what you make is already theirs to open. Do not zip it and do not use share_file for it: "
    "in your final message say which file to open and where it is."
)


def with_autonomy(system_prompt, autonomous, in_their_folder=False):
    """The standing instructions of an agent trusted to work alone. How it hands the work over depends on where it works:
    in its own workspace the user needs a download link, in a folder of the user's they already have the files."""
    if not autonomous:
        return system_prompt

    return f"{system_prompt}\n\n{AUTONOMOUS.replace('{handover}', IN_THEIR_FOLDER if in_their_folder else SHARE)}"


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
    workspace=None, trusted=False, checkpoint=None, resume=None, snapshots=None, budget=None, extra_tools=None, workflow=None, swarm=None, team=None, adopt=None, interject=None, hold=None,
):
    provider = provider or default_provider()

    if resume is not None:
        messages = resume
    else:
        messages = list(history or [])
        opening = f"{message}\n\n{workflow.brief()}" if workflow is not None else message
        messages.append({"role": "user", "content": opening, **({"images": images} if images else {})})

    helper_tools = allowed_tools  # a helper gets the tools its recruiter was given, and never the workflow's own

    if allowed_tools is not None:
        allowed_tools = [*allowed_tools, *PANEL_TOOLS]  # writing a document for the user never depends on which tools an agent has

    proposing = adopt is not None and workflow is None  # a job given no workflow may propose its own, for the user to approve

    if (workflow is not None or proposing) and allowed_tools is not None:
        allowed_tools = [*allowed_tools, WORKFLOW_TOOL, REOPEN_TOOL, PROPOSE_TOOL]  # following a workflow never depends on which tools an agent has

    recruiting = swarm is not None and swarm.may_recruit and (helper_tools is None or len(helper_tools) > 0)  # an agent with no tools has nothing to hand a helper

    leading = team is not None and team.may_assign and (helper_tools is None or len(helper_tools) > 0)

    if leading:
        team.allowed_tools = helper_tools
        allowed_tools = None if allowed_tools is None else [*allowed_tools, ASSIGN_TOOL, BOARD_TOOL, NOTE_TOOL]

    if recruiting:
        swarm.allowed_tools = helper_tools
        allowed_tools = None if allowed_tools is None else [*allowed_tools, SWARM_TOOL, REPORTS_TOOL]

    permissions = Permissions(None if allowed_tools is None else frozenset(allowed_tools))

    tools = build_tools(provider, notebook, portrait, workspace, trusted)

    if snapshots is not None:
        tools = tools + snapshots.tools(ask=not trusted)

    extra = list(extra_tools or [])
    tools = [tool for tool in tools if tool.name not in {added.name for added in extra}] + extra  # a tool given for this job replaces the general one of the same name

    if recruiting:
        tools = tools + swarm.tools()

    if leading:
        tools = tools + team.tools()

    flow = [workflow]  # the workflow in force. A job that proposes its own starts with none and gains one part way through

    if workflow is not None and approve is not None:
        workflow.approve = approve

    reported = progress

    def progress(event):  # noqa: F811
        """What the run reports as it goes. A look at a page also counts towards a phase that has to be looked at."""
        if event.get("kind") == "look" and flow[0] is not None:
            flow[0].note_look()

        if reported is not None:
            reported(event)
    plain_tools, plain_system = tools, system
    made = {}

    def adopted(definition):
        """Puts a workflow the user has just approved in force for the rest of the run."""
        flow[0] = adopt(definition)
        flow[0].approve = approve
        forget_thinking(messages)  # the rules the model works under have changed, which its signed reasoning would not survive

        for crew in (swarm, team):
            if crew is not None:
                crew.workflow = flow[0]  # helpers and builders work inside the same phase and scope from now on

        return flow[0]

    proposal = [proposal_tool(adopted)] if proposing else []

    def tools_now():
        key = id(flow[0])

        if key not in made:  # the same list while nothing changes, so the loop only looks again when a workflow is adopted
            made.clear()
            made[key] = plain_tools + (flow[0].tools() if flow[0] is not None else proposal)

        return made[key]

    def system_now():
        if flow[0] is None:
            return plain_system

        return f"{plain_system}\n\n{flow[0].system_block()}" if plain_system else flow[0].system_block()

    limits = {"max_steps": max_steps} if max_steps else {}

    async def go():
        return await run_loop(
            provider, messages, tools_now, system=system_now, permissions=permissions, approve=approve,
            deadline_seconds=deadline_seconds, progress=progress, stop=stop, checkin_every=checkin_every, checkpoint=checkpoint,
            before_tool=snapshots.before if snapshots is not None else None, budget=budget, interject=interject, hold=hold, **limits,
        )

    try:
        result = await finished(go, messages, flow, swarm if recruiting else None, interject, progress)
    finally:
        if recruiting:
            await swarm.close()  # no helper is left working for a lead that has gone

    return result


async def finished(go, messages, flow, swarm, interject=None, progress=None):
    """Runs the job to its end. An answer given while the workflow is part done, or while helpers are still working,
    is not the end: the agent is told what is outstanding and carries on."""
    def joined(result, more):
        more.steps = result.steps + more.steps
        more.trace = result.trace + more.trace
        more.image = more.image or result.image

        return more

    result = await go()
    nudges = 0

    # A model sometimes answers as if it were done part way through a workflow. It is told where it is and carries on,
    # a couple of times at most, so a workflow is not left half done without anyone noticing
    while flow[0] is not None and not flow[0].finished and not result.stopped_early and nudges < MAX_NUDGES:
        nudges += 1
        messages.append({"role": "user", "content": flow[0].nudge()})
        result = joined(result, await go())

    late = 0

    # Something the user said just as the agent was giving its answer was not heard. It is not dropped: the agent is
    # given it and carries on, so a message sent to a working agent always reaches it
    while not result.stopped_early and late < MAX_NUDGES and (said := take(interject)):
        late += 1

        for told in said:
            messages.append({"role": "user", "content": f"{TOLD_MARK}\n{told}"})
            notify(progress, {"kind": "told", "text": told})

        result = joined(result, await go())

    collected = 0

    # A lead that answers while helpers it did not wait for are still working has not seen their work. It is given
    # their reports and answers again, so nothing a helper did goes unread
    while swarm is not None and swarm.running and not result.stopped_early and collected < MAX_NUDGES:
        collected += 1
        messages.append({"role": "user", "content": f"[Helpers] You answered before reading these helpers' reports. Read them, deal with anything they leave to do, then give your final answer.\n\n{await swarm.reports(wait=True)}"})
        result = joined(result, await go())

    return result
