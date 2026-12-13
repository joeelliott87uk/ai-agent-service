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


class FlakyProvider:
    outcomes = []
    calls = 0

    async def list_models(self):
        FlakyProvider.calls += 1
        outcome = FlakyProvider.outcomes.pop(0)

        if isinstance(outcome, Exception):
            raise outcome

        return outcome


def fake_provider():
    return FakeProvider([], models=[CHAT, IMAGE])


@pytest.fixture
def clock(monkeypatch):
    now = {"seconds": 1000.0}
    monkeypatch.setattr(registry, "_now", lambda: now["seconds"])
    FlakyProvider.calls = 0
    return now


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

    assert response.json() == [{"id": "fake-image", "provider": "fake", "kind": "image", "capabilities": [], "reasoning": [], "adult": False, "context": None}]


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


def test_a_working_provider_is_not_asked_again_within_the_cache_window(monkeypatch, clock):
    use_fake_providers(monkeypatch, {"flaky": FlakyProvider})
    FlakyProvider.outcomes = [[CHAT], [CHAT]]

    asyncio.run(registry.load_models())
    clock["seconds"] += registry.CACHE_SECONDS - 1
    asyncio.run(registry.load_models())

    assert FlakyProvider.calls == 1

    clock["seconds"] += 2
    asyncio.run(registry.load_models())

    assert FlakyProvider.calls == 2


def test_a_failed_provider_is_retried_soon_instead_of_after_the_full_cache_time(monkeypatch, clock):
    use_fake_providers(monkeypatch, {"flaky": FlakyProvider, "fake": fake_provider})
    FlakyProvider.outcomes = [RuntimeError("provider down"), [CHAT]]

    first = asyncio.run(registry.load_models())
    assert [model.id for model in first] == ["fake-chat", "fake-image"]

    clock["seconds"] += registry.RETRY_SECONDS + 1
    second = asyncio.run(registry.load_models())

    assert [model.id for model in second] == ["fake-chat", "fake-chat", "fake-image"]
    assert registry.provider_status()["flaky"] == {"available": True, "models": 1}


def test_models_from_the_last_good_fetch_survive_an_outage(monkeypatch, clock):
    use_fake_providers(monkeypatch, {"flaky": FlakyProvider})
    FlakyProvider.outcomes = [[CHAT], RuntimeError("provider down")]

    asyncio.run(registry.load_models())
    clock["seconds"] += registry.CACHE_SECONDS + 1
    models = asyncio.run(registry.load_models())

    assert [model.id for model in models] == ["fake-chat"]
    assert registry.provider_status()["flaky"] == {"available": False, "models": 1}


def test_status_endpoint_reports_which_providers_are_up(monkeypatch):
    use_fake_providers(monkeypatch, {"broken": BrokenProvider, "fake": fake_provider})

    response = TestClient(app).get("/models/status")

    assert response.json() == {
        "broken": {"available": False, "models": 0},
        "fake": {"available": True, "models": 2},
    }


def test_a_run_is_told_how_much_its_model_takes_when_the_list_says(monkeypatch):
    class Sized(FlakyProvider):
        def __init__(self, model=None):
            pass

        async def list_models(self):
            return [ModelInfo(id="small-chat", provider="fake", kind="chat", context=8192), ModelInfo(id="any-chat", provider="fake", kind="chat")]

    use_fake_providers(monkeypatch, {"fake": Sized})

    assert asyncio.run(registry.get_provider("small-chat")).context == 8192
    assert getattr(asyncio.run(registry.get_provider("any-chat")), "context", None) is None
