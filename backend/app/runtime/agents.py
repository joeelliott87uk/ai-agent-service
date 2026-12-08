from app.providers.openai_provider import create_response, MODEL
from app.tools.file_tools import read_file, tools
import json
import base64
import time


async def agent_turn(model, tools, messages):
    ## Send the message
    response = await create_response(model, tools, messages)

    messages += response.output

    tool_was_called = False
    image_base64 = None

    for item in response.output:
        print(item.type)
        if item.type == "function_call":
            if item.name == "read_file":
                tool_was_called = True
                args = json.loads(item.arguments)
                try:
                    content = read_file(args["path"])
                except Exception as e:
                    content = f"Error: {e}"

                # 4. Provide function call results to the model
                messages.append(
                    {
                        "type": "function_call_output",
                        "call_id": item.call_id,
                        "output": content,
                    }
                )
        # Save the image to a file
        image_data = [
            output.result
            for output in response.output
            if output.type == "image_generation_call"
        ]

        if image_data:
            image_base64 = image_data[0]
            with open("image.png", "wb") as f:
                f.write(base64.b64decode(image_base64))

    if tool_was_called:
        response = await create_response(model, tools, messages)
        messages += response.output

    return response.output_text, image_base64


async def agent_loop(model, tools):
    start = time.time()

    messages = []

    while True:
        ## Get the user input
        message = input("What is happening today? Me:")

        if message == "quit":
            break

        messages.append({"role": "user", "content": message})

        print("AI:", await agent_turn(model, tools, messages))

        elapsed = time.time() - start

        if elapsed >= 20 * 60:
            break


async def run_agent(message, history=None):
    messages = list(history or [])
    messages.append({"role": "user", "content": message})

    return await agent_turn(MODEL, tools, messages)