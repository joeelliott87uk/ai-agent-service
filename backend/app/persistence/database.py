import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.persistence.models import Agent, Base

load_dotenv()

database_url = os.getenv("DATABASE_URL")

if not database_url:
    raise RuntimeError("DATABASE_URL is not set. Copy backend/.env.example to backend/.env.")

connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
engine = create_engine(database_url, connect_args=connect_args)
SessionLocal = sessionmaker(engine)

DEFAULT_AGENT = {
    "name": "Luna",
    "description": "A friendly general-purpose assistant.",
    "gender": "female",
    "model_id": "gpt-6-luna",
    "voice_id": None,
    "headshot": "",
    "system_prompt": "You are Luna, a helpful assistant.",
}


def get_session():
    with SessionLocal() as session:
        yield session


def init_db():
    Base.metadata.create_all(engine)

    with SessionLocal() as session:
        if session.scalar(select(Agent).limit(1)) is None:
            session.add(Agent(**DEFAULT_AGENT))
            session.commit()