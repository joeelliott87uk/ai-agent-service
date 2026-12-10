import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, select, text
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


def add_missing_columns(target=None):
    """create_all makes tables that are missing but never adds a column to one that exists. So a column added in a later
    version is added here, which spares a migration. A column with no default and no room for empty is left to a person."""
    target = target or engine
    inspector = inspect(target)

    with target.begin() as connection:
        for table in Base.metadata.sorted_tables:
            if not inspector.has_table(table.name):
                continue

            have = {column["name"] for column in inspector.get_columns(table.name)}

            for column in table.columns:
                if column.name in have:
                    continue

                if not column.nullable and column.server_default is None:
                    raise RuntimeError(f"Column {table.name}.{column.name} needs a migration: it cannot be empty and has no default.")

                kind = column.type.compile(dialect=target.dialect)
                default = f" DEFAULT {column.server_default.arg}" if column.server_default is not None else ""
                connection.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {kind}{default}'))


def init_db():
    Base.metadata.create_all(engine)
    add_missing_columns()

    with SessionLocal() as session:
        if session.scalar(select(Agent).limit(1)) is None:
            session.add(Agent(**DEFAULT_AGENT))
            session.commit()