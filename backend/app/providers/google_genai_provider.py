from dotenv import load_dotenv
from google import genai



load_dotenv()
client = genai.Client()

async def send_request(model, message):
    response = await client.aio.interactions.create(model=model, input=message)

    output = response.output_text

    return output

