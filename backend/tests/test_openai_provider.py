import asyncio
from types import SimpleNamespace

from app.providers import openai_provider
from app.providers.openai_provider import (
    OpenAIProvider,
    parse_arguments,
    provider_capabilities,
    to_openai_input,
    to_openai_tools,
)
from app.runtime.capabilities import IMAGE_GENERATION, VISION, WEB_SEARCH
from app.runtime.types import Tool


def test_tools_are_sent_as_strict_functions_and_nothing_else():
    tool = Tool(name="add", description="Add", parameters={"type": "object"}, function=lambda: 0)

    converted = to_openai_tools([tool])

    assert converted == [{
        "type": "function",
        "name": "add",
        "strict": True,
        "description": "Add",
        "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},  # closed up as the tool was made
    }]


def test_the_provider_declares_that_it_can_generate_images():
    assert "image_generation" in OpenAIProvider.capabilities


def test_valid_arguments_are_parsed():
    assert parse_arguments('{"path": "notes.txt"}') == {"path": "notes.txt"}


def test_malformed_arguments_are_passed_on_as_text_for_the_loop_to_reject():
    assert parse_arguments('{"path": "notes.t') == '{"path": "notes.t'


def test_input_replays_raw_and_converts_tool_results():
    raw_item = {"type": "function_call", "call_id": "c1", "name": "add", "arguments": "{}"}
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None, "raw": [raw_item]},
        {"role": "tool", "tool_call_id": "c1", "content": "3"},
    ]

    items = to_openai_input(messages)

    assert items[0] == {"role": "user", "content": "hi"}
    assert items[1] == raw_item
    assert items[2] == {"type": "function_call_output", "call_id": "c1", "output": "3"}


def test_plain_text_history_becomes_an_assistant_message():
    messages = [{"role": "assistant", "content": "earlier answer"}]

    assert to_openai_input(messages) == [{"role": "assistant", "content": "earlier answer"}]


def test_a_user_message_with_images_becomes_text_plus_input_images():
    messages = [{"role": "user", "content": "this is me", "images": ["abc123"]}]

    assert to_openai_input(messages) == [{"role": "user", "content": [
        {"type": "input_text", "text": "this is me"},
        {"type": "input_image", "image_url": "data:image/png;base64,abc123"},
    ]}]


def test_only_modern_models_get_vision_and_web_search():
    assert provider_capabilities("gpt-6-luna") == {IMAGE_GENERATION, VISION, WEB_SEARCH}
    assert provider_capabilities("gpt-4") == {IMAGE_GENERATION}


class FakeClient:
    sent = None

    def __init__(self):
        self.responses = self

    async def create(self, **kwargs):
        FakeClient.sent = kwargs
        return SimpleNamespace(output=[], output_text="ok")


def complete(monkeypatch, tools):
    monkeypatch.setattr(openai_provider, "AsyncOpenAI", FakeClient)
    provider = OpenAIProvider("gpt-6-luna")

    asyncio.run(provider.complete([{"role": "user", "content": "hi"}], tools))

    return FakeClient.sent


def test_no_tools_means_no_tools_field_is_sent(monkeypatch):
    assert "tools" not in complete(monkeypatch, [])


def test_tools_are_sent_when_there_are_some(monkeypatch):
    tool = Tool(name="add", description="Add", parameters={"type": "object"}, function=lambda: 0)

    assert complete(monkeypatch, [tool])["tools"][0]["name"] == "add"


class SearchClient:
    sent = None

    def __init__(self):
        self.responses = self

    async def create(self, **kwargs):
        SearchClient.sent = kwargs
        note = SimpleNamespace(type="url_citation", title="Example", url="https://example.com/a")
        other = SimpleNamespace(type="file_citation")
        message = SimpleNamespace(type="message", content=[SimpleNamespace(annotations=[note, other])])
        call = SimpleNamespace(type="web_search_call")
        return SimpleNamespace(output=[call, message], output_text="It is sunny.")


def test_search_uses_the_native_web_search_tool_and_returns_the_cited_sources(monkeypatch):
    monkeypatch.setattr(openai_provider, "AsyncOpenAI", SearchClient)
    provider = OpenAIProvider("gpt-6-luna")

    text, sources = asyncio.run(provider.search("weather in London"))

    assert SearchClient.sent["tools"] == [{"type": "web_search"}]
    assert SearchClient.sent["input"] == "weather in London"
    assert text == "It is sunny."
    assert sources == [("Example", "https://example.com/a")]

def test_a_model_family_that_does_not_exist_yet_is_a_chat_model_with_every_ability():
    from app.providers.openai_provider import classify, reasoning_levels

    for future in ("gpt-7-nova", "gpt-12", "o9-mini", "chatgpt-next"):
        assert classify(future) == "chat" and provider_capabilities(future) == {IMAGE_GENERATION, VISION, WEB_SEARCH}

    assert reasoning_levels("gpt-7-nova") == ("low", "medium", "high") and reasoning_levels("gpt-4o") == () and reasoning_levels("chatgpt-next") == ()
    assert provider_capabilities("gpt-4") == {IMAGE_GENERATION} and provider_capabilities("gpt-4o") == {IMAGE_GENERATION, VISION, WEB_SEARCH}  # only the old ones lack anything
    assert classify("text-embedding-9") == "embedding" and classify("gpt-image-9") == "image" and classify("davinci-002") == "other"
