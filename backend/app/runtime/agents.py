from functools import lru_cache

from app.providers.openai_provider import OpenAIProvider
from app.runtime.loop import run_loop
from app.tools.file_tools import TOOLS


@lru_cache
def default_provider():
    return OpenAIProvider()


async def run_agent(message, history=None, provider=None, system=None):
    provider = provider or default_provider()

    messages = list(history or [])
    messages.append({"role": "user", "content": message})

    return await run_loop(provider, messages, TOOLS, system=system)