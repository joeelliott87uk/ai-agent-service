from functools import lru_cache

from app.providers.openai_provider import OpenAIProvider
from app.runtime.loop import run_loop
from app.runtime.permissions import Permissions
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

    return (reply.message or "").strip() or None


async def run_agent(
    message, history=None, provider=None, system=None, allowed_tools=None, notebook=None, images=None, portrait=None,
    approve=None, max_steps=None, deadline_seconds=None, progress=None, stop=None, checkin_every=None,
    workspace=None, trusted=False, checkpoint=None, resume=None, snapshots=None, budget=None, extra_tools=None,
):
    provider = provider or default_provider()

    if resume is not None:
        messages = resume
    else:
        messages = list(history or [])
        messages.append({"role": "user", "content": message, **({"images": images} if images else {})})

    permissions = Permissions(None if allowed_tools is None else frozenset(allowed_tools))

    tools = build_tools(provider, notebook, portrait, workspace, trusted)

    if snapshots is not None:
        tools = tools + snapshots.tools(ask=not trusted)

    tools = tools + list(extra_tools or [])

    limits = {"max_steps": max_steps} if max_steps else {}

    return await run_loop(
        provider, messages, tools, system=system, permissions=permissions, approve=approve,
        deadline_seconds=deadline_seconds, progress=progress, stop=stop, checkin_every=checkin_every, checkpoint=checkpoint,
        before_tool=snapshots.before if snapshots is not None else None, budget=budget, **limits,
    )