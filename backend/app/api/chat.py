import logging
import time
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.api.run_service import finish_run, give_up, start_run, team_board, team_notes, workflow_run
from app.auth.deps import current_user
from app.auth.owners import agent_for, workflow_for
from app.media.headshots import load_portrait, save_chat_image
from app.media.images import MAX_IMAGE_CHARS, MAX_IMAGES, prepare_image
from app.persistence.database import get_session
from app.persistence.models import Agent, Attachment, Conversation, Message, now
from app.persistence.notebook import Notebook
from app.providers.registry import get_provider
from app.runtime.agents import describe_appearance, run_agent, with_autonomy, with_identity, with_notes
from app.runtime.approvals import approvals
from app.runtime.capabilities import VISION, capabilities_for
from app.runtime import folders, job_costs, swarm
from app.runtime.loop import env_int
from app.runtime import pricing
from app.runtime.pricing import Budget
from app.runtime.recall import recall_output_tool
from app.runtime import reasoning
from app.runtime.runs import detail_for, runs
from app.runtime.swarm import Swarm
from app.runtime.team import Team
from app.tools.share_tools import share_file_tool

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
FOLDER_NOTE = (
    "Your workspace for this job is the user's own project folder, {name}, on their computer. The files in it are their real files, not copies, "
    "so look at what is there before you change anything, keep to what you were asked, and do not tidy or delete things that are not yours to touch. "
    "The folder is for the code project only: do not save pictures, documents or anything else you make for the user in conversation into it."
)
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
    workflow_id: uuid.UUID | None = None  # the workflow a new run should follow
    max_changed_lines: int | None = Field(default=None, ge=0, le=100_000)  # this job's own change limit, over the workflow's. 0 for none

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

    if request.workflow_id:
        workflow_for(session, request.workflow_id, user)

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
    budget = Budget(agent.model_id, JOB_BUDGET_DOLLARS if agent.autonomous else None)
    pricing.current_budget.set(budget)  # so an image, a web search or a look at the headshot during the run is charged to it
    appearance = await appearance_of(agent, provider, session)
    notebook = Notebook(session, agent.id)
    identity = with_identity(agent.system_prompt, agent.name, agent.gender, appearance)
    system = with_notes(with_autonomy(identity, agent.autonomous), notebook.prompt_block())
    history = recent_history(conversation.messages) if conversation else []
    limits = (
        {"max_steps": AUTONOMOUS_STEPS, "deadline_seconds": AUTONOMOUS_SECONDS, "checkin_every": CHECKIN_EVERY}
        if agent.autonomous else {}
    )
    run_id, resume, checkpoint, saved_turn, workspace = start_run(session, request, agent, conversation, text)
    snapshots = folders.snapshots_for(agent.id, workspace, run_id)

    if not folders.own(agent.id, workspace):
        system = f"{system}\n\n{FOLDER_NOTE.format(name=workspace.name)}"

    flow = workflow_run(session, request, run_id, workspace, snapshots.changed_lines)
    guess = job_costs.estimate_for(session, agent)
    bill = job_costs.begin(session, agent, run_id, budget, guess)  # saved as it grows, so a run cut off part way is still billed
    started = time.monotonic()
    reasoning.chosen.set(agent.reasoning)
    run = runs.start(agent.id)
    run.workflow = flow  # so the page can show which phase the run is in while it works
    trusted = agent.autonomous and TRUST_AUTONOMOUS
    limits_on_helpers = swarm.load(session, agent.owner_id)
    budget.ask_every = limits_on_helpers["spend_check_dollars"] or None  # the owner is asked before the job spends past each such amount
    board, save_board = team_board(session, run_id)
    notes, save_notes = team_notes(session, run_id)
    team = Team(
        limits_on_helpers, run_agent, agent.name, agent.model_id, agent.tools, workspace if agent.autonomous else None, trusted,
        budget, workflow=flow, approve=lambda tool, arguments: approvals.ask(agent.id, tool, arguments), progress=run.record, stop=run.stop,
        board=board, save=save_board, copies=folders.copies(agent.id, workspace), notes=notes, save_notes=save_notes,
    )  # only an autonomous agent, which is trusted with long jobs, leads a team
    run.team = team
    helpers = Swarm(
        limits_on_helpers, run_agent, agent.name, agent.model_id, agent.tools, workspace, trusted, budget,
        workflow=flow, snapshots=snapshots, approve=lambda tool, arguments: approvals.ask(agent.id, tool, arguments),
        progress=run.record, stop=run.stop, copies=folders.copies(agent.id, workspace),
    )

    try:
        result = await run_agent(
            text, history, provider, system, agent.tools, notebook, images, load_portrait(agent.headshot),
            approve=lambda tool, arguments: approvals.ask(agent.id, tool, arguments),
            progress=run.record, stop=run.stop, **limits,
            workspace=workspace, trusted=trusted,
            checkpoint=checkpoint.save, resume=resume, snapshots=snapshots,
            budget=budget, extra_tools=[recall_output_tool(session.get_bind(), run_id), share_file_tool(workspace, agent.id)],
            workflow=flow, swarm=helpers, team=team,
        )
    except BaseException:
        give_up(session, run_id)
        raise
    finally:
        runs.finish(agent.id, run); approvals.forget(agent.id)

    run.report(agent.name, result)
    budget.report(agent.name)
    cost = job_costs.record(session, agent, run_id, result, budget, time.monotonic() - started, guess, bill)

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
        "log": {**run.log(), "cost": cost},
        "conversation_id": str(conversation.id),
        "run": finish_run(session, run_id, conversation.id, result),
        "workflow": flow.state() if flow else None,
        "team": team.state(),
    }
