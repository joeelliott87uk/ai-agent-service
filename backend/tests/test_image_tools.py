import asyncio
import base64

from app.providers.fake_provider import FakeProvider
from app.runtime.agents import run_agent
from app.runtime.loop import TOOL_TIMEOUT_SECONDS
from app.runtime.types import ModelReply, ToolCall
from app.tools.image_tools import generate_image_tool

PNG = b"png-bytes"
ENCODED = base64.b64encode(PNG).decode()
DRAW = ModelReply(tool_calls=[ToolCall(id="1", name="generate_image", arguments={"prompt": "a cat"})])


class ImageProvider(FakeProvider):
    capabilities = frozenset({"image_generation"})

    def __init__(self, replies, fail=False):
        super().__init__(replies)
        self.prompts = []
        self.fail = fail

    async def generate_image(self, prompt):
        self.prompts.append(prompt)

        if self.fail:
            raise RuntimeError("quota exceeded")

        return PNG


def test_a_provider_that_can_generate_images_gets_the_image_tool():
    provider = ImageProvider([ModelReply(message="hi")])

    asyncio.run(run_agent("hello", provider=provider))

    assert provider.tool_names[0] == ["read_file", "write_file", "web_fetch", "generate_image", "github_read", "github_issues", "open_pull_request", "run_command"]     


def test_a_provider_without_the_capability_does_not():
    provider = FakeProvider([ModelReply(message="hi")])

    asyncio.run(run_agent("hello", provider=provider))

    assert provider.tool_names[0] == ["read_file", "write_file", "web_fetch", "github_read", "github_issues", "open_pull_request", "run_command"]  


def test_the_image_goes_to_the_user_and_only_a_short_note_goes_to_the_model():
    provider = ImageProvider([DRAW, ModelReply(message="Here is your cat")])

    result = asyncio.run(run_agent("draw a cat", provider=provider))

    assert provider.prompts == ["a cat"]
    assert result.image == ENCODED
    assert result.text == "Here is your cat"
    assert result.steps[0]["result"] == "The image was generated and is now shown to the user."
    assert ENCODED not in str(provider.calls[-1])


def test_a_failed_image_generation_is_reported_to_the_model():
    provider = ImageProvider([DRAW, ModelReply(message="I could not draw that")], fail=True)

    result = asyncio.run(run_agent("draw a cat", provider=provider))

    assert result.image is None
    assert result.steps[0]["result"] == "Error: quota exceeded"


def test_invalid_image_arguments_are_rejected_before_any_generation():
    provider = ImageProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="generate_image", arguments={})]),
        ModelReply(message="Let me rephrase"),
    ])

    result = asyncio.run(run_agent("draw", provider=provider))

    assert provider.prompts == []
    assert "'prompt' is a required property" in result.steps[0]["result"]


def test_image_generation_gets_more_time_than_an_ordinary_tool():
    tool = generate_image_tool(lambda prompt: None)

    assert tool.timeout > TOOL_TIMEOUT_SECONDS
