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
    workspace=None, trusted=False,
):
    provider = provider or default_provider()

    messages = list(history or [])
    messages.append({"role": "user", "content": message, **({"images": images} if images else {})})

    permissions = Permissions(None if allowed_tools is None else frozenset(allowed_tools))

    tools = build_tools(provider, notebook, portrait, workspace, trusted)

    limits = {"max_steps": max_steps} if max_steps else {}

    return await run_loop(
        provider, messages, tools, system=system, permissions=permissions, approve=approve,
        deadline_seconds=deadline_seconds, progress=progress, stop=stop, checkin_every=checkin_every, **limits,
    )