import uuid

from sqlalchemy import Text, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str]
    description: Mapped[str]
    gender: Mapped[str]
    model_id: Mapped[str]
    voice_id: Mapped[str | None]
    headshot: Mapped[str]
    system_prompt: Mapped[str] = mapped_column(Text)