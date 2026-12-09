import asyncio
import base64

from app.providers.openai_provider import OpenAIProvider
from app.runtime.loop import run_loop
from app.tools.catalog import build_tools


async def ask(tool, arguments):
    print("  [approval needed]", tool, arguments)

    return input("  Allow? (y/N): ").strip().lower() == "y"


async def main():
    provider = OpenAIProvider()
    tools = build_tools(provider)
    messages = []

    while True:
        text = input("Me: ")

        if text == "quit":
            break

        messages.append({"role": "user", "content": text})
        result = await run_loop(provider, messages, tools, approve=ask)

        for step in result.steps:
            print("  [tool]", step["tool"], step["arguments"])
        print("AI:", result.text)

        if result.image:
            with open("image.png", "wb") as f:
                f.write(base64.b64decode(result.image))
            print("(image saved to image.png)")


asyncio.run(main())
