import base64

from app.runtime.types import Tool, ToolResult

IMAGE_TOOL_TIMEOUT_SECONDS = 90


def generate_image_tool(generate):
    async def run(prompt):
        png = await generate(prompt)
        return ToolResult(
            text="The image was generated and is now shown to the user.",
            image=base64.b64encode(png).decode(),
        )

    return Tool(
        name="generate_image",
        description="Generate an image from a text description and show it to the user. Use this when the user asks you to draw, create or generate a picture.",
        parameters={
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "A detailed description of the image to generate.",
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
        function=run,
        timeout=IMAGE_TOOL_TIMEOUT_SECONDS,
    )
