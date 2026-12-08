import asyncio
from app.runtime.agents import agent_loop
from app.tools.file_tools import tools

asyncio.run(agent_loop("gpt-6-luna", tools))