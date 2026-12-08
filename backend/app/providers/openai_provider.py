from dotenv import load_dotenv
from openai import AsyncOpenAI
from app.runtime.types import ModelReply


# Load environment variables and initialise the client.

load_dotenv()
client = AsyncOpenAI()

MODEL = "gpt-6-luna"

async def complete(messages, tools):
    response = await client.responses.create(model=MODEL, input=messages)

    return ModelReply(message=response.output_text)


async def create_response(model, tools, messages):
    return await client.responses.create(model=model, tools=tools, input=messages, reasoning={"effort": "low"})
