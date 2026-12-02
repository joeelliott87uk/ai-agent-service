from app.providers.openai_provider import send_request

async def run_agent(message):
    model = "gpt-6-luna"

    response = await send_request(model, message)

    return response


