from dotenv import load_dotenv
from openai import AsyncOpenAI

# Load environment variables and initialise the client.

load_dotenv()
client = AsyncOpenAI()

async def send_request(model, message):
    response = await client.responses.create(model=model, input=message)

    output = response.output_text

    return output

