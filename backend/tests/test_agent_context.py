import asyncio
import base64

import pytest

from app.media import headshots
from app.media.headshots import load_portrait
from app.providers.fake_provider import FakeProvider
from app.runtime.agents import describe_appearance, with_identity
from app.runtime.types import ModelReply

PNG = b"fake-png-bytes"
ENCODED = base64.b64encode(PNG).decode()


@pytest.mark.parametrize("gender, expected", [
    ("female", "a woman (she/her)"),
    ("male", "a man (he/him)"),
    ("non-binary", "non-binary (they/them)"),
])
def test_the_persona_follows_the_gender_set_on_the_agent(gender, expected):
    prompt = with_identity("Be precise.", "MacKenzie", gender)

    assert prompt.startswith("Your name is MacKenzie. Your persona is " + expected)


def test_the_agents_own_system_prompt_is_kept_after_the_identity():
    assert with_identity("Be precise.", "MacKenzie", "male").endswith("\n\nBe precise.")


def test_an_unrecognised_gender_leaves_the_system_prompt_alone():
    assert with_identity("Be precise.", "MacKenzie", "") == "Be precise."


def test_the_stored_appearance_becomes_part_of_the_identity():
    prompt = with_identity("Be precise.", "MacKenzie", "male", "A man in his thirties with short dark hair.")

    assert "This is what you look like: A man in his thirties with short dark hair." in prompt
    assert prompt.endswith("\n\nBe precise.")


def test_there_is_no_appearance_line_when_nothing_has_been_described():
    assert "what you look like" not in with_identity("Be precise.", "MacKenzie", "male")


def test_the_portrait_is_shown_to_the_model_once_with_no_tools_and_the_answer_is_cleaned_up():
    provider = FakeProvider([ModelReply(message="  A woman with red curly hair.  \n")])

    description = asyncio.run(describe_appearance(provider, ENCODED))

    assert description == "A woman with red curly hair."
    assert provider.calls[0][0]["images"] == [ENCODED]
    assert provider.tool_names == [[]]


def test_an_empty_description_counts_as_none():
    provider = FakeProvider([ModelReply(message="   ")])

    assert asyncio.run(describe_appearance(provider, ENCODED)) is None


@pytest.fixture
def portrait_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(headshots, "HEADSHOT_DIR", tmp_path)
    (tmp_path / "me.png").write_bytes(PNG)
    (tmp_path.parent / "secret.png").write_bytes(b"not a headshot")
    return tmp_path


def test_a_stored_headshot_is_loaded_as_base64(portrait_dir):
    assert load_portrait("/media/headshots/me.png") == ENCODED


@pytest.mark.parametrize("url", [
    "",
    None,
    "https://example.com/me.png",
    "/media/headshots/missing.png",
    "/media/headshots/../secret.png",
    "/media/headshots/sub/me.png",
])
def test_anything_that_is_not_a_stored_headshot_loads_nothing(portrait_dir, url):
    assert load_portrait(url) is None