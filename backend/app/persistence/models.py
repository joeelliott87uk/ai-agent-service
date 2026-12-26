import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, ForeignKey, String, Text, UniqueConstraint, Uuid, text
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
    adult: Mapped[bool] = mapped_column(default=False, server_default=text("0"))  # the owner uses this agent for adult content. It only takes effect on a model that allows it
    reasoning: Mapped[str | None]
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)  # empty only for agents made before accounts
    conversations: Mapped[list["Conversation"]] = relationship(cascade="all, delete-orphan")
    notes: Mapped[list["Note"]] = relationship(cascade="all, delete-orphan")
    run_records: Mapped[list["RunRecord"]] = relationship(cascade="all, delete-orphan")
    job_costs: Mapped[list["JobCost"]] = relationship(cascade="all, delete-orphan")
    folders: Mapped[list["TrustedFolder"]] = relationship(cascade="all, delete-orphan")


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id"), index=True)
    title: Mapped[str]
    adult: Mapped[bool] = mapped_column(default=False, server_default=text("0"))  # some of it was written with adult content allowed, so it is never sent to a model that does not allow it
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
    adult: Mapped[bool] = mapped_column(default=False, server_default=text("0"))  # saved with adult content allowed. Kept away from every model that does not allow it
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
    workflow: Mapped[dict | None] = mapped_column(JSON)  # the workflow this run follows, copied when it started so a later edit cannot change a run in progress
    phase: Mapped[int] = mapped_column(default=0, server_default=text("0"))  # which phase of that workflow it has reached
    team: Mapped[list | None] = mapped_column(JSON)  # the task board of a run that leads a team: its parts and how each one stands
    team_notes: Mapped[list | None] = mapped_column(JSON)  # the project notes the lead, the builders and the checker share
    images: Mapped[dict | None] = mapped_column(JSON)  # how many images the job may make and how many it has made
    folder: Mapped[str | None] = mapped_column(Text)  # the trusted folder the run works in. Empty when it works in the agent's own workspace
    reviewed: Mapped[dict | None] = mapped_column(JSON)  # the files of this job the owner has accepted, each with what it held when they did, so a file changed again is waiting again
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


class Workflow(Base):
    """A structure its owner wrote for an agent to follow: named phases, done in order, each with its own instructions
    and an optional gate that must be passed before the next one starts."""

    __tablename__ = "workflows"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)  # empty only while sign-in is off
    name: Mapped[str]
    description: Mapped[str] = mapped_column(Text, default="")
    scope: Mapped[str | None] = mapped_column(Text)  # what the job may and may not touch, shown to the agent in every phase
    phases: Mapped[list] = mapped_column(JSON)
    max_changed_lines: Mapped[int | None]  # the most lines a job may add and remove, so a small job cannot rewrite the project. Empty for no limit
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now)



class Approval(Base):
    """One thing an agent asked the user to approve, and what they said. Kept so a question outlives the page being
    closed, so a kind of action allowed for a whole job stays allowed when that job is paused and carried on, and so
    there is a record of who allowed what."""

    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    worker: Mapped[str | None] = mapped_column(String(200))  # who is asking: the agent, or the helper or builder working for it
    tool: Mapped[str] = mapped_column(String(100))
    covers: Mapped[str] = mapped_column(String(120))  # the kind of action a yes for the whole job allows
    arguments: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="waiting")  # waiting, approved, denied, or lapsed when the server stopped first
    remember: Mapped[bool] = mapped_column(default=False)  # True when the yes was for the rest of the job
    reason: Mapped[str | None] = mapped_column(Text)  # why the user said no, when they gave a reason. The agent is told it
    created_at: Mapped[datetime] = mapped_column(default=now)
    decided_at: Mapped[datetime | None]



class McpServer(Base):
    """A tool server the owner has connected, such as their hosting company's. It is either a program started on this
    machine or a server at an address on the internet that the owner has signed in to. Its tools are offered to the
    owner's agents. The keys a program needs are named here and kept with the other secrets."""

    __tablename__ = "mcp_servers"
    __table_args__ = (UniqueConstraint("owner_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)  # empty only while sign-in is off
    name: Mapped[str] = mapped_column(String(24))
    command: Mapped[str] = mapped_column(Text)  # empty for a server that is at an address and not a program on this machine
    secrets: Mapped[list] = mapped_column(JSON, default=list)  # the names of the secrets handed to it as environment variables. For a server at an address: the one secret that is its key, when it is connected with a pasted key
    url: Mapped[str | None] = mapped_column(Text)  # the address of a server that lives on the internet
    auth: Mapped[dict | None] = mapped_column(JSON)  # what a sign-in to such a server left: the key, the one that renews it, and where it is renewed. Never shown and never sent to a model
    enabled: Mapped[bool | None] = mapped_column(default=True)  # False keeps it connected and offers none of its tools to agents
    updated_at: Mapped[datetime] = mapped_column(default=now)


class Secret(Base):
    """A key the owner entered for the apps their agents build, such as a payment provider's test key. It is handed to
    the sandbox as an environment variable and to nothing else: no model is ever sent one."""

    __tablename__ = "secrets"
    __table_args__ = (UniqueConstraint("owner_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)  # empty only while sign-in is off
    name: Mapped[str] = mapped_column(String(64))
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(default=now)



class PanelDoc(Base):
    """A document or a checklist an agent wrote for the user, shown in the panel beside the chat. It belongs to the
    agent, so it is there in every chat with that agent. Writing one with a title already in use replaces it."""

    __tablename__ = "panel_docs"
    __table_args__ = (UniqueConstraint("agent_id", "title"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))  # doc or checklist
    content: Mapped[str] = mapped_column(Text, default="")  # a doc's words, as markdown
    items: Mapped[list] = mapped_column(JSON, default=list)  # a checklist's lines, each {"text": ..., "done": ...}
    yours: Mapped[bool] = mapped_column(default=False, server_default=text("0"))  # True when the user has changed it since the agent last read it, so the agent cannot write over what they typed
    shared: Mapped[bool] = mapped_column(default=False, server_default=text("0"))  # True when the user has opened it to all of their agents, to read and to carry on
    held: Mapped[bool] = mapped_column(default=False, server_default=text("0"))  # True for a job's plan, which the tool itself keeps: no agent can rewrite it and its lines are ticked by the work
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now)


class Setting(Base):
    """One group of settings for one owner, such as the limits on recruiting helper agents. Nothing they hold is fixed
    in code: the code only has the defaults for a setting nobody has changed."""

    __tablename__ = "settings"
    __table_args__ = (UniqueConstraint("owner_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)  # empty only while sign-in is off
    name: Mapped[str]
    value: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(default=now)


class UsageEntry(Base):
    """Money spent outside any run, such as a headshot made from the agent form, so that everything the service pays
    for is written down somewhere and can be added up. What runs cost is in JobCost."""

    __tablename__ = "usage_ledger"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)  # empty only while sign-in is off
    agent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # no foreign key: a headshot is often made before its agent exists
    context: Mapped[str] = mapped_column(index=True)  # what the money was for, such as agent_headshot_creation
    kind: Mapped[str]  # image, search or tokens
    model_id: Mapped[str]
    dollars: Mapped[float]
    price_is_a_guess: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=now)


class JobCost(Base):
    """What one piece of work by an agent cost, kept so the next job can be estimated from real work instead of a guess.
    A run that was paused and carried on has a line for each stretch, with the same run id."""

    __tablename__ = "job_costs"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id"), index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)  # no foreign key: old runs are pruned, their cost is kept
    model_id: Mapped[str] = mapped_column(index=True)
    reasoning: Mapped[str | None]
    autonomous: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str]  # finished, paused or stopped
    dollars: Mapped[float]
    price_is_a_guess: Mapped[bool] = mapped_column(default=False)
    input_tokens: Mapped[int] = mapped_column(default=0)
    cached_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    requests: Mapped[int] = mapped_column(default=0)
    steps: Mapped[int] = mapped_column(default=0)
    seconds: Mapped[float] = mapped_column(default=0)
    estimate: Mapped[float | None]  # what the job was expected to cost before it started
    created_at: Mapped[datetime] = mapped_column(default=now)


class TrustedFolder(Base):
    """A real folder on this computer that an agent may work in. Deleting a row only ends the trust: the folder is never touched."""

    __tablename__ = "trusted_folders"
    __table_args__ = (UniqueConstraint("agent_id", "path"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id"), index=True)
    path: Mapped[str] = mapped_column(Text)  # the real path, with any link already followed
    in_use: Mapped[bool] = mapped_column(default=True)  # the one the agent works in now
    project_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)  # set when the agent was let into a project, and empty for a folder trusted for this agent alone
    created_at: Mapped[datetime] = mapped_column(default=now)


class Project(Base):
    """A folder the owner has opened to work in. It belongs to the owner and not to any agent: any of their agents can be
    let into it, several at once, and what the owner locks in it no agent may change, move or delete. Closing a project
    only removes this row and the agents' way in: the folder and everything in it are never touched."""

    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)  # empty only while sign-in is off
    name: Mapped[str]
    path: Mapped[str] = mapped_column(Text)  # the real path, with any link already followed
    locked: Mapped[list[str]] = mapped_column(JSON, default=list)  # paths inside the folder, with forward slashes, that agents may read and never change
    servers: Mapped[list | None] = mapped_column(JSON)  # servers the owner added by hand: a name, a folder in the project and the command that starts it
    runs: Mapped[list | None] = mapped_column(JSON)  # commands the owner saved to run again: a name, a folder in the project and the command
    databases: Mapped[list | None] = mapped_column(JSON)  # databases the owner connected by hand: a name and its address, password included, which never leaves the server
    queries: Mapped[list | None] = mapped_column(JSON)  # queries the owner saved: a name, the database's key and the SQL
    created_at: Mapped[datetime] = mapped_column(default=now)
    opened_at: Mapped[datetime] = mapped_column(default=now)  # when the owner last opened it, so the newest comes first


class ToolSession(Base):
    """One sitting of an outside coding tool, such as Claude Code or Codex, run in a project from the Code window. It is
    a job like an agent's: what it changed is saved for the owner to review, under this id."""

    __tablename__ = "tool_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    folder: Mapped[str] = mapped_column(Text)  # the project's folder when it ran
    tool: Mapped[str] = mapped_column(String(80))  # which tool, by the short name it is known by here
    title: Mapped[str] = mapped_column(String(200))  # that tool's name as the owner reads it
    status: Mapped[str] = mapped_column(index=True, default="running")  # running or finished
    reviewed: Mapped[dict | None] = mapped_column(JSON)  # the files the owner has accepted, the same as for an agent's job
    plan: Mapped[dict | None] = mapped_column(JSON)  # the plan it proposed and the owner agreed to, with the phase it has reached
    steps: Mapped[list | None] = mapped_column(JSON)  # what it did, step by step, for a tool that says before each step
    flags: Mapped[list | None] = mapped_column(JSON)  # what was put back or refused because the owner had locked it
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now)
    deleted_at: Mapped[datetime | None]  # removed, and kept so another device can be told it was


class CodeComment(Base):
    """A comment an agent left on lines of a file in a project, when the owner asked it to review their code. It is shown
    on those lines in the editor until the owner resolves it. Made to be shared between devices one day: its id is
    unique anywhere, it says when it last changed, it is marked as deleted and not removed, and its path is the one
    inside the project, never a full path of one computer."""

    __tablename__ = "code_comments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    path: Mapped[str] = mapped_column(Text)  # inside the project, with forward slashes
    line: Mapped[int]
    end_line: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(200))  # the agent that wrote it, by the name it had then
    run_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    resolved: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now)
    deleted_at: Mapped[datetime | None]
