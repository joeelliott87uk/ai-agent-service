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