import logging
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.api.run_service import finish_run, give_up, start_run
from app.auth.deps import current_user
from app.auth.owners import agent_for
from app.media.headshots import load_portrait, save_chat_image
from app.media.images import MAX_IMAGE_CHARS, MAX_IMAGES, prepare_image
from app.persistence.database import get_session
from app.persistence.models import Agent, Attachment, Conversation, Message, now
from app.persistence.notebook import Notebook
from app.providers.registry import get_provider
from app.runtime.agents import describe_appearance, run_agent, with_autonomy, with_identity, with_notes
from app.runtime.approvals import approvals
from app.runtime.capabilities import VISION, capabilities_for
from app.runtime.loop import env_int
from app.runtime.pricing import Budget
from app.runtime.recall import recall_output_tool
from app.runtime import reasoning
from app.runtime.runs import detail_for, runs
from app.runtime.snapshots import Snapshots
from app.tools.share_tools import share_file_tool
from app.tools.workspace_tools import agent_workspace

router = APIRouter()
log = logging.getLogger(__name__)

MAX_MESSAGE_CHARS = 100_000
MAX_HISTORY_MESSAGES = 100
MAX_HISTORY_CHARS = 24_000
TITLE_CHARS = 60
IMAGE_ONLY_MESSAGE = "Please take a look at the attached image."
AUTONOMOUS_STEPS = env_int("AUTONOMOUS_STEPS", 200)
AUTONOMOUS_SECONDS = env_int("AUTONOMOUS_SECONDS", 60 * 60)
JOB_BUDGET_DOLLARS = env_int("JOB_BUDGET_DOLLARS", 20)  # an autonomous run stops when it has spent this much
CHECKIN_EVERY = 5
RECAP_STEPS = 15
TRUST_AUTONOMOUS = True  # an autonomous agent works in its own workspace without asking; network commands and pull requests still ask


def saved_reply(result):
    """What goes into the history. A run cut short keeps a note of its work, so the next turn does not start blind."""
    text = result.text or ""

    if not getattr(result, "stopped_early", False) or not result.steps:
        return text

    done = [f"- {step['tool']} {detail_for(step['tool'], step['arguments']) or ''}".rstrip() for step in result.steps[-RECAP_STEPS:]]

    return f"{text}\n\nBefore this stopped, these steps had been done:\n" + "\n".join(done)


class HistoryMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class ChatRequest(BaseModel):
    message: str = Field(max_length=MAX_MESSAGE_CHARS)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=MAX_HISTORY_MESSAGES)
    agent_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    images: list[Annotated[str, Field(max_length=MAX_IMAGE_CHARS)]] = Field(default_factory=list, max_length=MAX_IMAGES)
    resume_run: uuid.UUID | None = None

    @model_validator(mode="after")
    def needs_something_to_say(self):
        if not self.message and not self.images:
            raise ValueError("message must not be empty")

        return self


def recent_history(messages):
    """The newest stored messages that fit the budget, so a long chat never costs more than a fixed amount."""
    kept = []
    used = 0

    for message in reversed(messages):
        if not message.content:
            continue

        used += len(message.content)
        if used > MAX_HISTORY_CHARS or len(kept) >= MAX_HISTORY_MESSAGES:
            break

        kept.append({"role": message.role, "content": message.content})

    kept.reverse()

    while kept and kept[0]["role"] != "user":
        kept.pop(0)

    return kept


def title_for(text):
    line = " ".join(text.split())

    return line if len(line) <= TITLE_CHARS else line[:TITLE_CHARS - 1].rstrip() + "…"


async def appearance_of(agent, provider, session):
    if agent.appearance:
        return agent.appearance

    portrait = load_portrait(agent.headshot)

    if not portrait or VISION not in capabilities_for("chat", getattr(provider, "capabilities", ())):
        return None

    try:
        agent.appearance = await describe_appearance(provider, portrait)
        session.commit()
    except Exception as error:
        log.warning("Could not describe %s's headshot: %s", agent.name, error)
        session.rollback()

    return agent.appearance


@router.post("/chat")
async def chat_route(request: ChatRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    if request.agent_id:
        agent_for(session, request.agent_id, user)

    return await chat(request, session)


async def chat(request: ChatRequest, session):
    if not request.agent_id:
        if request.images:
            raise HTTPException(status_code=422, detail="images are only for agent chats")

        history = [message.model_dump() for message in request.history]
        result = await run_agent(request.message, history)

        return {"response": result.text or "", "image": result.image, "steps": result.steps}

    if request.history:
        raise HTTPException(status_code=422, detail="history is only for chats without an agent")

    agent = session.get(Agent, request.agent_id)

    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")

    conversation = None
    if request.conversation_id:
        conversation = session.get(Conversation, request.conversation_id)

        if conversation is None or conversation.agent_id != agent.id:
            raise HTTPException(status_code=404, detail="Conversation not found")

    try:
        provider = await get_provider(agent.model_id)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    images = []
    if request.images:
        if VISION not in capabilities_for("chat", getattr(provider, "capabilities", ())):
            raise HTTPException(status_code=422, detail=f"{agent.model_id} cannot look at images")

        try:
            images = [prepare_image(image) for image in request.images]
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error))

    text = request.message if request.message.strip() else IMAGE_ONLY_MESSAGE
    appearance = await appearance_of(agent, provider, session)
    notebook = Notebook(session, agent.id)
    identity = with_identity(agent.system_prompt, agent.name, agent.gender, appearance)
    system = with_notes(with_autonomy(identity, agent.autonomous), notebook.prompt_block())
    history = recent_history(conversation.messages) if conversation else []
    limits = (
        {"max_steps": AUTONOMOUS_STEPS, "deadline_seconds": AUTONOMOUS_SECONDS, "checkin_every": CHECKIN_EVERY}
        if agent.autonomous else {}
    )
    run_id, resume, checkpoint, saved_turn = start_run(session, request, agent, conversation, text)
    budget = Budget(agent.model_id, JOB_BUDGET_DOLLARS if agent.autonomous else None)
    reasoning.chosen.set(agent.reasoning)
    run = runs.start(agent.id)

    try:
        result = await run_agent(
            text, history, provider, system, agent.tools, notebook, images, load_portrait(agent.headshot),
            approve=lambda tool, arguments: approvals.ask(agent.id, tool, arguments),
            progress=run.record, stop=run.stop, **limits,
            workspace=agent_workspace(agent.id), trusted=agent.autonomous and TRUST_AUTONOMOUS,
            checkpoint=checkpoint.save, resume=resume, snapshots=Snapshots(agent_workspace(agent.id), run_id),
            budget=budget, extra_tools=[recall_output_tool(session.get_bind(), run_id), share_file_tool(agent_workspace(agent.id), agent.id)],
        )
    except BaseException:
        give_up(session, run_id)
        raise
    finally:
        runs.finish(agent.id, run); approvals.forget(agent.id)

    run.report(agent.name, result)
    budget.report(agent.name)

    image = save_chat_image(result.image) if result.image else None

    if conversation is None:
        conversation = Conversation(agent_id=agent.id, title=title_for(text))
        session.add(conversation)

    attachments = [Attachment(url=save_chat_image(image)) for image in images]
    if not saved_turn:
        conversation.messages.append(Message(role="user", content=text, attachments=attachments))
    conversation.messages.append(Message(role="assistant", content=saved_reply(result), image=image))
    conversation.updated_at = now()
    session.commit()

    return {
        "response": result.text or "",
        "image": image,
        "steps": result.steps,
        "log": run.log(),
        "conversation_id": str(conversation.id),
        "run": finish_run(session, run_id, conversation.id, result),
    }
