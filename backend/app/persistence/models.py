import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, ForeignKey, Text, UniqueConstraint, Uuid, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.tools.catalog import tool_names


def now():
    return datetime.now(timezone.utc)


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
    tools: Mapped[list[str]] = mapped_column(JSON, default=tool_names)
    appearance: Mapped[str | None] = mapped_column(Text)
    autonomous: Mapped[bool] = mapped_column(default=False)
    reasoning: Mapped[str | None]
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)  # empty only for agents made before accounts
    conversations: Mapped[list["Conversation"]] = relationship(cascade="all, delete-orphan")
    notes: Mapped[list["Note"]] = relationship(cascade="all, delete-orphan")
    run_records: Mapped[list["RunRecord"]] = relationship(cascade="all, delete-orphan")


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id"), index=True)
    title: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(default=now)
    messages: Mapped[list["Message"]] = relationship(cascade="all, delete-orphan", order_by="Message.id")


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("conversations.id"), index=True)
    role: Mapped[str]
    content: Mapped[str] = mapped_column(Text)
    image: Mapped[str | None]
    created_at: Mapped[datetime | None] = mapped_column(default=now)  # empty for messages saved before this existed
    feedback: Mapped[str | None]  # up or down, when the person rated a reply
    attachments: Mapped[list["Attachment"]] = relationship(cascade="all, delete-orphan", order_by="Attachment.id")


class Attachment(Base):
    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id"), index=True)
    url: Mapped[str]


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=now)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(unique=True, index=True)  # only a hash is kept, never the token itself
    created_at: Mapped[datetime] = mapped_column(default=now)
    expires_at: Mapped[datetime]


class Note(Base):
    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    source: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=now)


class RunRecord(Base):
    """One run of an agent, kept in the database so it survives a crash, a restart or an API failure and can be resumed."""

    __tablename__ = "run_records"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id"), index=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # no foreign key: deleting the chat must not block anything
    goal: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(index=True)  # running, paused, stopped, finished or discarded
    reason: Mapped[str | None] = mapped_column(Text)
    saved_turn: Mapped[bool] = mapped_column(default=False)  # whether the question and the reply are in the conversation yet
    auto_resumes: Mapped[int] = mapped_column(default=0, server_default=text("0"))  # how many times it has carried on by itself
    resume_after: Mapped[datetime | None]  # when a paused run should carry on by itself, if it should
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now)
    messages: Mapped[list["RunMessage"]] = relationship(cascade="all, delete-orphan", order_by="RunMessage.seq")


class RunMessage(Base):
    """One message of a run's conversation with the model, in order. Together they are the run's saved state."""

    __tablename__ = "run_messages"
    __table_args__ = (UniqueConstraint("run_id", "seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run_records.id"), index=True)
    seq: Mapped[int]
    data: Mapped[dict] = mapped_column(JSON)