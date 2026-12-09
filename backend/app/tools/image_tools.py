import base64

from app.runtime.types import Tool, ToolResult

IMAGE_TOOL_TIMEOUT_SECONDS = 90

SELF_PORTRAIT = (
    "Use the person in the reference photo as the subject. Keep their face, hair and features exactly the same. "
)


def generate_image_tool(generate, edit=None, portrait=None):
    """edit and portrait together let the agent draw itself, using its headshot as the reference."""
    can_draw_itself = edit is not None and bool(portrait)

    async def run(prompt, use_my_headshot=False):
        if use_my_headshot and can_draw_itself:
            png = await edit(base64.b64decode(portrait), SELF_PORTRAIT + prompt)
        else:
            png = await generate(prompt)

        return ToolResult(
            text="The image was generated and is now shown to the user.",
            image=base64.b64encode(png).decode(),
        )

    properties = {
        "prompt": {
            "type": "string",
            "description": "A detailed description of the image to generate.",
        },
    }
    description = "Generate an image from a text description and show it to the user. Use this when the user asks you to draw, create or generate a picture."

    if can_draw_itself:
        properties["use_my_headshot"] = {
            "type": "boolean",
            "description": "True when the picture shows you, so your face matches your headshot. False otherwise.",
        }

    return Tool(
        name="generate_image",
        description=description,
        parameters={
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
        function=run,
        timeout=IMAGE_TOOL_TIMEOUT_SECONDS,
    )