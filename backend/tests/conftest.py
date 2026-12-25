import os

# Must be set before any app code is imported, so tests never touch the real database.
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH", "off")  # the tests that are about signing in switch it on themselves

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.media import headshots
from app.persistence.models import Base


@pytest.fixture(autouse=True)
def throwaway_workspace(tmp_path_factory, monkeypatch):
    """Every test gets its own empty place for agents' workspaces, so a test run leaves nothing behind in the real one."""
    from app.tools import file_tools

    monkeypatch.setattr(file_tools, "WORKSPACE", tmp_path_factory.mktemp("workspace"))


@pytest.fixture(autouse=True)
def throwaway_media(tmp_path_factory, monkeypatch):
    """Pictures a test makes go somewhere throwaway too, never into the real media folder."""
    from app.media import headshots

    media = tmp_path_factory.mktemp("media")

    for name in ("HEADSHOT_DIR", "CHAT_IMAGE_DIR"):
        folder = media / name.lower()
        folder.mkdir()
        monkeypatch.setattr(headshots, name, folder)


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    with sessionmaker(engine)() as session:
        yield session


@pytest.fixture
def fake_images(monkeypatch, tmp_path):
    prompts = []

    async def fake_image(prompt):
        prompts.append(prompt)
        return b"fake-png"

    monkeypatch.setattr(headshots, "generate_image", fake_image)
    monkeypatch.setattr(headshots, "HEADSHOT_DIR", tmp_path)
    headshots.limiter.hits.clear()

    return prompts


@pytest.fixture(autouse=True)
def plain_installers(monkeypatch):
    """Tests see a computer with only pip and npm, whatever this one has, so none depends on the machine it runs on. A
    test about the shared store says which installers it has."""
    from app.runtime import store

    monkeypatch.setattr(store, "installer", lambda kind: None)
