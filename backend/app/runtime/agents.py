from functools import lru_cache

from app.providers.openai_provider import OpenAIProvider
from app.runtime.loop import run_loop
from app.runtime.permissions import Permissions
from app.tools.catalog import build_tools


@lru_cache
def default_provider():
    return OpenAIProvider()


async def run_agent(message, history=None, provider=None, system=None, allowed_tools=None):
    provider = provider or default_provider()

    messages = list(history or [])
    messages.append({"role": "user", "content": message})

    permissions = Permissions(None if allowed_tools is None else frozenset(allowed_tools))

    return await run_loop(provider, messages, build_tools(provider), system=system, permissions=permissions)
