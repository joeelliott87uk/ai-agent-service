from sqlalchemy import select

from app.persistence.database import SessionLocal, init_db
from app.persistence.models import Agent


def test_agent_can_be_saved_and_read_back(session):
    session.add(Agent(
        name="Luna",
        description="Test agent",
        gender="female",
        model_id="gpt-6-luna",
        voice_id=None,
        headshot="luna.png",
        system_prompt="Be helpful.",
    ))
    session.commit()

    saved = session.scalars(select(Agent)).one()

    assert saved.name == "Luna"
    assert saved.gender == "female"
    assert saved.id is not None
    assert saved.voice_id is None


def test_init_db_seeds_the_default_agent_only_once():
    init_db()
    init_db()

    with SessionLocal() as session:
        agents = session.scalars(select(Agent)).all()

    assert len(agents) == 1