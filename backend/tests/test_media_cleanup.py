import os
import time

import pytest
from fastapi.testclient import TestClient

from app.media.cleanup import ORPHAN_GRACE_SECONDS, remove_orphan_headshots
from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime.types import ModelInfo
from main import app

CHAT = ModelInfo(id="fake-chat", provider="fake", kind="chat")
OLD = ORPHAN_GRACE_SECONDS + 60


def make_file(folder, name, age_seconds):
    path = folder / name
    path.write_bytes(b"png")
    moment = time.time() - age_seconds
    os.utime(path, (moment, moment))
    return path


def save_agent(session, headshot):
    agent = Agent(
        name="Atlas",
        description="",
        gender="female",
        model_id="fake-chat",
        voice_id=None,
        headshot=headshot,
        system_prompt="Be precise.",
    )
    session.add(agent)
    session.commit()
    return agent


def test_an_old_unused_headshot_is_removed(session, fake_images, tmp_path):
    orphan = make_file(tmp_path, "orphan.png", OLD)

    removed = remove_orphan_headshots(session)

    assert removed == 1
    assert not orphan.exists()


def test_a_headshot_an_agent_uses_is_kept(session, fake_images, tmp_path):
    used = make_file(tmp_path, "used.png", OLD)
    save_agent(session, "/media/headshots/used.png")

    removed = remove_orphan_headshots(session)

    assert removed == 0
    assert used.exists()


def test_a_recent_unused_headshot_is_kept_because_it_may_be_a_preview(session, fake_images, tmp_path):
    preview = make_file(tmp_path, "preview.png", 10)

    removed = remove_orphan_headshots(session)

    assert removed == 0
    assert preview.exists()


def test_files_that_are_not_headshot_images_are_left_alone(session, fake_images, tmp_path):
    note = make_file(tmp_path, "notes.txt", OLD)

    remove_orphan_headshots(session)

    assert note.exists()


@pytest.fixture
def client(session, monkeypatch, fake_images):
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda: FakeProvider([], models=[CHAT])})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()
    registry.clear_cache()


def agent_body(headshot):
    return {
        "name": "Atlas",
        "description": "",
        "gender": "female",
        "model_id": "fake-chat",
        "system_prompt": "Be precise.",
        "headshot": headshot,
    }


def test_replacing_an_agents_headshot_removes_the_old_file(client, tmp_path):
    old_file = make_file(tmp_path, "old.png", 5)
    new_file = make_file(tmp_path, "new.png", 5)
    agent_id = client.post("/agents", json=agent_body("/media/headshots/old.png")).json()["id"]

    response = client.put(f"/agents/{agent_id}", json=agent_body("/media/headshots/new.png"))

    assert response.status_code == 200
    assert not old_file.exists()
    assert new_file.exists()


def test_saving_an_agent_without_changing_its_headshot_keeps_the_file(client, tmp_path):
    headshot_file = make_file(tmp_path, "same.png", 5)
    agent_id = client.post("/agents", json=agent_body("/media/headshots/same.png")).json()["id"]

    client.put(f"/agents/{agent_id}", json=agent_body("/media/headshots/same.png"))

    assert headshot_file.exists()