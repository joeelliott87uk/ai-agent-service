from pathlib import Path

from fastapi.testclient import TestClient

from app.media import headshots
from main import app


def random_body(**changes):
    body = {"mode": "random", "name": "Luna", "description": "helper", "gender": "female"}
    body.update(changes)
    return body


def test_random_prompt_matches_the_gender():
    female = headshots.build_random_prompt("Luna", "helper", "female")
    male = headshots.build_random_prompt("Atlas", "helper", "male")
    neutral = headshots.build_random_prompt("Sky", "helper", "non-binary")

    assert "woman" in female
    assert "woman" not in male and " man " in male
    assert "androgynous" in neutral


def test_random_headshot_saves_a_file_and_returns_its_url(fake_images, tmp_path):
    response = TestClient(app).post("/headshots", json=random_body())

    url = response.json()["url"]
    assert response.status_code == 200
    assert url.startswith("/media/headshots/")
    assert (tmp_path / Path(url).name).read_bytes() == b"fake-png"
    assert "woman" in fake_images[0]


def test_random_needs_a_name_and_gender(fake_images):
    client = TestClient(app)

    assert client.post("/headshots", json=random_body(name="")).status_code == 422
    assert client.post("/headshots", json=random_body(gender=None)).status_code == 422
    assert fake_images == []


def test_prompt_mode_uses_the_users_prompt(fake_images):
    response = TestClient(app).post(
        "/headshots",
        json={"mode": "prompt", "prompt": "friendly woman with red curly hair"},
    )

    assert response.status_code == 200
    assert "red curly hair" in fake_images[0]


def test_empty_prompt_is_rejected(fake_images):
    response = TestClient(app).post("/headshots", json={"mode": "prompt", "prompt": "  "})

    assert response.status_code == 422
    assert fake_images == []


def test_requests_over_the_limit_are_blocked(fake_images, monkeypatch):
    monkeypatch.setattr(headshots, "limiter", headshots.RateLimiter(limit=2, window_seconds=3600))
    client = TestClient(app)

    assert client.post("/headshots", json=random_body()).status_code == 200
    assert client.post("/headshots", json=random_body()).status_code == 200
    assert client.post("/headshots", json=random_body()).status_code == 429
    assert len(fake_images) == 2


def test_old_hits_stop_counting():
    limiter = headshots.RateLimiter(limit=1, window_seconds=10)
    limiter.hits["a"] = [0.0]

    assert limiter.allow("a") is True
    assert limiter.allow("a") is False


def test_generation_failure_is_a_502(fake_images, monkeypatch):
    async def broken(prompt):
        raise RuntimeError("image service down")

    monkeypatch.setattr(headshots, "generate_image", broken)

    response = TestClient(app).post("/headshots", json=random_body())

    assert response.status_code == 502