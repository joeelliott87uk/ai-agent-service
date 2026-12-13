from types import SimpleNamespace

import pytest

from app.providers.google_genai_provider import (
    GoogleProvider,
    classify,
    first_image,
    grounded_sources,
    provider_capabilities,
    to_gemini_input,
)
from app.runtime.capabilities import IMAGE_GENERATION, VISION, WEB_SEARCH
from app.runtime.types import ToolCall


def test_classify_uses_actions_and_names():
    assert classify("gemini-3.5-flash", ["generateContent"]) == "chat"
    assert classify("gemini-3-pro-image", ["generateContent"]) == "image"
    assert classify("gemini-nano-banana-3", ["generateContent"]) == "image"
    assert classify("gemini-embedding-001", ["embedContent"]) == "embedding"
    assert classify("deep-research-max-preview-04-2026", ["generateContent"]) == "other"
    assert classify("gemma-4-31b-it", ["generateContent"]) == "other"


def test_tool_results_carry_the_tool_name():
    call = ToolCall(id="c1", name="read_file", arguments={"path": "notes.txt"})
    messages = [
        {"role": "user", "content": "read my notes"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [call],
            "raw": [{"type": "function_call", "id": "c1", "name": "read_file", "arguments": {"path": "notes.txt"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "hello"},
    ]

    steps = to_gemini_input(messages)

    assert steps[0]["type"] == "user_input"
    assert steps[-1] == {
        "type": "function_result",
        "name": "read_file",
        "call_id": "c1",
        "result": [{"type": "text", "text": "hello"}],
    }


def part(text=None, data=None):
    return SimpleNamespace(text=text, inline_data=SimpleNamespace(data=data) if data else None)


def test_the_provider_declares_that_it_can_generate_images():
    assert "image_generation" in GoogleProvider.capabilities


def test_first_image_skips_text_parts():
    response = SimpleNamespace(parts=[part(text="Here is your picture"), part(data=b"png-bytes")])

    assert first_image(response) == b"png-bytes"


@pytest.mark.parametrize("parts", [[], None, [part(text="Sorry, no image")]])
def test_a_response_without_an_image_is_an_error(parts):
    with pytest.raises(RuntimeError, match="did not return an image"):
        first_image(SimpleNamespace(parts=parts))


def test_a_user_message_with_images_becomes_text_plus_image_parts():
    messages = [{"role": "user", "content": "this is me", "images": ["abc123"]}]

    assert to_gemini_input(messages) == [{
        "type": "user_input",
        "content": [
            {"type": "text", "text": "this is me"},
            {"type": "image", "data": "abc123", "mime_type": "image/png"},
        ],
    }]


def test_gemini_models_get_vision_and_web_search_and_others_do_not():
    assert provider_capabilities("gemini-3.5-flash") == {IMAGE_GENERATION, VISION, WEB_SEARCH}
    assert provider_capabilities("gemma-4-31b-it") == {IMAGE_GENERATION}


def grounded(*chunks):
    metadata = SimpleNamespace(grounding_chunks=list(chunks))
    return SimpleNamespace(candidates=[SimpleNamespace(grounding_metadata=metadata)])


def test_grounded_sources_are_read_from_the_web_chunks():
    response = grounded(
        SimpleNamespace(web=SimpleNamespace(title="Example", uri="https://example.com/a")),
        SimpleNamespace(web=None),
        SimpleNamespace(web=SimpleNamespace(title="No link", uri=None)),
    )

    assert grounded_sources(response) == [("Example", "https://example.com/a")]


def test_an_answer_with_no_grounding_has_no_sources():
    assert grounded_sources(SimpleNamespace(candidates=[SimpleNamespace(grounding_metadata=None)])) == []
    assert grounded_sources(SimpleNamespace(candidates=None)) == []

def test_a_model_family_that_does_not_exist_yet_is_a_chat_model_with_every_ability():
    for future in ("gemini-4-neon", "gemini-9-argon", "helium-1"):
        assert classify(future, ["generateContent"]) == "chat" and provider_capabilities(future) == {IMAGE_GENERATION, VISION, WEB_SEARCH}

    assert classify("helium-1-image", ["generateContent"]) == "image" and classify("helium-1-tts", ["generateContent"]) == "speech"
    assert classify("helium-1", ["predict"]) == "other"  # it has to be a model that answers
