import asyncio

import pytest
from fastapi.testclient import TestClient

from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.providers.openai_provider import classify
from app.runtime.types import ModelInfo
from main import app

CHAT = ModelInfo(id="fake-chat", provider="fake", kind="chat")
IMAGE = ModelInfo(id="fake-image", provider="fake", kind="image")


class BrokenProvider:
    async def list_models(self):
        raise RuntimeError("provider down")


def fake_provider():
    return FakeProvider([], models=[CHAT, IMAGE])


def use_fake_providers(monkeypatch, providers):
    monkeypatch.setattr(registry, "PROVIDERS", providers)
    registry.clear_cache()


def test_classify_sorts_models_by_kind():
    expected = {
        "gpt-6-luna": "chat",
        "gpt-5-mini": "chat",
        "gpt-4o": "chat",
        "o3": "chat",
        "gpt-image-2.6-flare": "image",
        "tts-1": "speech",
        "whisper-1": "transcription",
        "gpt-4o-mini-transcribe": "transcription",
        "text-embedding-3-small": "embedding",
        "omni-moderation-latest": "moderation",
        "gpt-realtime-2": "realtime",
        "gpt-audio": "audio",
        "gpt-5-search-api": "other",
        "gpt-5.3-codex": "other",
    }

    for model_id, kind in expected.items():
        assert classify(model_id) == kind


def test_models_endpoint_returns_the_full_list(monkeypatch):
    use_fake_providers(monkeypatch, {"fake": fake_provider})

    response = TestClient(app).get("/models")

    assert [model["id"] for model in response.json()] == ["fake-chat", "fake-image"]


def test_models_endpoint_can_filter_by_kind(monkeypatch):
    use_fake_providers(monkeypatch, {"fake": fake_provider})

    response = TestClient(app).get("/models?kind=image")

    assert response.json() == [{"id": "fake-image", "provider": "fake", "kind": "image"}]


def test_one_broken_provider_does_not_hide_the_others(monkeypatch):
    use_fake_providers(monkeypatch, {"broken": BrokenProvider, "fake": fake_provider})

    response = TestClient(app).get("/models")

    assert len(response.json()) == 2


def test_unknown_model_is_rejected(monkeypatch):
    use_fake_providers(monkeypatch, {"fake": fake_provider})

    with pytest.raises(ValueError):
        asyncio.run(registry.find_model("not-a-real-model"))


def test_only_chat_models_can_run_an_agent(monkeypatch):
    use_fake_providers(monkeypatch, {"fake": fake_provider})

    with pytest.raises(ValueError):
        asyncio.run(registry.get_provider("fake-image"))