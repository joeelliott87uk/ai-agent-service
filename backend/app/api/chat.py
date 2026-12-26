import asyncio
import logging
import time
import uuid
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.api.run_service import adopt_workflow, close_job, finish_run, give_up, image_count, start_run, team_board, team_notes, workflow_run
from app.auth.deps import current_user
from app.auth.owners import agent_for, workflow_for
from app.media.headshots import load_portrait, save_chat_image
from app.media.documents import MAX_DOCUMENT_CHARS, MAX_DOCUMENTS, attached, read_document
from app.media.images import MAX_IMAGE_CHARS, MAX_IMAGES, prepare_image
from app.persistence.database import get_session
from app.persistence.models import Agent, Attachment, Conversation, Message, now
from app.persistence.notebook import Notebook
from app.providers.registry import find_model, get_provider, list_models
from app.runtime.agents import describe_appearance, run_agent, with_autonomy, with_identity, with_notes
from app.runtime.approvals import approvals
from app.runtime.capabilities import VISION
from app.runtime import abilities, api_requests, changes, code_notes, content, databases, debug, git_host, git_panel, intel, folders, test_tree, job_costs, locks, panel, swarm, vault, workflows
from app.runtime import images as job_images
from app.runtime.loop import env_int
from app.runtime import pricing
from app.auth.sessions import auth_required
from app.runtime import mcp, pushes
from app.runtime.approvals import DIRECT_PUSH
from app.runtime.pricing import Budget
from app.runtime.quality import Gates
from app.tools import dev_server
from app.runtime.recall import recall_output_tool
from app.runtime import reasoning
from app.runtime.runs import detail_for, heard, runs
from app.runtime.snapshots import MUTATING, read_only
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
DOCUMENT_ONLY_MESSAGE = "Please take a look at the attached document."
AUTONOMOUS_STEPS = env_int("AUTONOMOUS_STEPS", 200)
AUTONOMOUS_SECONDS = env_int("AUTONOMOUS_SECONDS", 60 * 60)
CHECKIN_EVERY = 5
RECAP_STEPS = 15
FOLDER_NOTE = (
    "Your workspace for this job is the user's own project folder, {name}, on their computer. The files in it are their real files, not copies, "
    "so look at what is there before you change anything, keep to what you were asked, and do not tidy or delete things that are not yours to touch. "
    "The folder is for the project: files that belong to it, such as the images of a website you are building, go in it. "
    "Things you make only to show or hand to the user in conversation, such as a one-off picture or a report they asked to read, do not."
)
LOOKING_NOTE = (
    "Right now the user has the file {path} open in their editor, with the cursor on line {line}.{selected}{unsaved} "
    "When they say \"this file\", \"here\" or a line number without naming a file, this is the file and these are the lines they mean. "
    "Read it before you answer about it. It is where they are looking, not the edge of the question: when what they ask "
    "reaches past this one file, such as whether it is needed, what uses it or how it fits the rest, look at the files "
    "around it and at how the project uses it before you answer, and answer for the project, not for the file alone."
)
PLAN_FIRST_NOTE = (
    "The user wants a plan before anything is changed in this job. Read what you need to, then call propose_workflow: lay the work out in phases, say what each one produces, "
    "and put an approval gate after every phase whose result the user should look at before you go on. Until they have approved it, every step that would change a file is refused. "
    "If they send it back with a reason, change the plan and propose it again."
)
PLAN_FIRST_HELD = (
    "Error: this job needs a plan first and none has been approved yet, so nothing was changed. "
    "Call propose_workflow with the phases of the work, and carry on once the user has approved it."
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


class Document(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    data: str = Field(max_length=MAX_DOCUMENT_CHARS)  # the file, as base64


class LookingAt(BaseModel):
    """What the user has in front of them in Code as they send a message: the file, and where in it."""
    path: str = Field(min_length=1, max_length=1000)  # inside the project, with forward slashes
    line: int = Field(ge=1, le=10_000_000)
    selected: tuple[int, int] | None = None  # the first and last line of what is selected, when something is
    unsaved: bool = False  # what is in the editor has not been saved, so the file on disk is behind it


def looking_note(workspace, looking):
    """What the agent is told about the file the user has open. Nothing, unless that file really is in the folder the
    agent is working in: the path is never taken on trust."""
    if looking is None:
        return ""

    try:
        file = (workspace / looking.path).resolve()
        inside = file.is_relative_to(Path(workspace).resolve()) and file.is_file()
    except (OSError, ValueError):
        inside = False

    if not inside:
        return ""

    first, last = looking.selected or (None, None)
    selected = "" if first is None else f" They have line {first} selected." if first == last else f" They have lines {first} to {last} selected."
    unsaved = " They have changes in it that are not saved yet, so the file on disk is behind what they see." if looking.unsaved else ""

    return LOOKING_NOTE.format(path=file.relative_to(Path(workspace).resolve()).as_posix(), line=looking.line, selected=selected, unsaved=unsaved)


class Pointed(BaseModel):
    """One thing the user points at with a message in Code. What it names is looked up again here before the agent is told."""

    kind: Literal["file", "folder", "selection", "terminal", "changes"]
    path: str | None = Field(default=None, max_length=1000)  # a file or folder in the project, or the file a selection is in
    first: int | None = Field(default=None, ge=1)  # the lines of a selection
    last: int | None = Field(default=None, ge=1)
    text: str | None = Field(default=None, max_length=code_notes.SELECTION_CHARS)  # the selected text
    terminal: str | None = Field(default=None, max_length=80)  # the id of one of the project's terminals


class ChatRequest(BaseModel):
    message: str = Field(max_length=MAX_MESSAGE_CHARS)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=MAX_HISTORY_MESSAGES)
    agent_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    images: list[Annotated[str, Field(max_length=MAX_IMAGE_CHARS)]] = Field(default_factory=list, max_length=MAX_IMAGES)
    documents: list[Document] = Field(default_factory=list, max_length=MAX_DOCUMENTS)  # PDFs, Word and text files. Their text is read here and given to the model
    budget_dollars: float | None = Field(default=None, gt=0, le=10_000)  # the most this job may spend, set by the user as they send it. None for the amount in the settings
    resume_run: uuid.UUID | None = None
    workflow_id: uuid.UUID | None = None  # the workflow a new run should follow
    max_changed_lines: int | None = Field(default=None, ge=0, le=100_000)  # this job's own change limit, over the workflow's. 0 for none
    looking_at: LookingAt | None = None  # the file the user has open in Code, so "line 10" needs no explaining
    context: list[Pointed] = Field(default_factory=list, max_length=code_notes.MOST_POINTED)  # what the user points at with this message
    plan_first: bool = False  # the agent must have a workflow approved before it changes anything in this job

    @model_validator(mode="after")
    def needs_something_to_say(self):
        if not self.message and not self.images and not self.documents:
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

    if not portrait:
        return None

    try:
        eyes = provider if abilities.has(provider, VISION) else (await abilities.lender(VISION, "complete") or (None, None))[1]

        if eyes is None:
            return None  # no model on the account can look at the headshot

        agent.appearance = await describe_appearance(eyes, portrait)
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


async def image_job(session, agent, provider, run_id, limits):
    """The job's pictures and how many it may make, for an agent that is allowed to make images. None when it is not.
    An account with nothing that makes images still gets the tools, since cutting and checking pictures need no image model:
    asking for a new picture then says plainly what is missing."""
    if job_images.GENERATE_TOOL not in (agent.tools or []):
        return None

    made_by, model_id = await job_images.maker(provider, limits["image_model"]) or (job_images.NoMaker(), None)
    state, save = image_count(session, run_id, limits["images_without_asking"])

    job = job_images.ImageJob(made_by.make_image, model_id, state, save, load_portrait(agent.headshot))
    job.given = lambda: job_images.GIVEN.pop(agent.id, [])  # the user's own pictures, dropped onto the card that asked

    return job


async def chat(request: ChatRequest, session):
    if not request.agent_id:
        if request.images or request.documents:
            raise HTTPException(status_code=422, detail="images and documents are only for agent chats")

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
        adult = bool(agent.adult and (await find_model(agent.model_id)).adult)  # the owner wants it and this model allows it
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    if conversation is not None and conversation.adult and not adult:
        raise HTTPException(status_code=409, detail=(
            "This chat holds adult content, and the agent is now on a model that must not be sent it. "
            "Start a new chat, or put the agent back on a model that allows adult content."
        ))

    images = []
    if request.images:
        try:
            images = [prepare_image(image) for image in request.images]
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error))

    text = request.message if request.message.strip() else IMAGE_ONLY_MESSAGE if images or not request.documents else DOCUMENT_ONLY_MESSAGE
    asked = text  # the user's own words, without any document, for the chat's title

    try:  # a document is read into the message itself, so it stays in the chat for later questions, on any model
        text = "\n\n".join([text, *(attached(*read_document(document.name, document.data)) for document in request.documents)])
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    limits_on_helpers = swarm.load(session, agent.owner_id)
    budget = Budget(agent.model_id, (request.budget_dollars or limits_on_helpers["job_budget_dollars"]) if agent.autonomous else None)
    pricing.current_budget.set(budget)  # so an image, a web search or a look at the headshot during the run is charged to it
    said, shown = text, images

    if images and not abilities.has(provider, VISION):  # a model that cannot see is told what the user's pictures show, by one that can
        said, shown = f"{text}\n\n{await abilities.in_words(images, 'The user attached these to their message.')}", []

    appearance = await appearance_of(agent, provider, session)
    owners = [agent.owner_id] if auth_required() or agent.owner_id is None else [None, agent.owner_id]  # with sign-in off, what is saved belongs to nobody and serves every agent
    vault.current.set({name: value for owner in owners for name, value in vault.load(session, owner).items()})  # for the sandbox only: no model is sent one
    content.adult.set(adult)  # a provider with a filter of its own leaves it on unless this is set
    notebook = Notebook(session, agent.id, adult=adult)  # on any other model the adult notes and chats are not there at all
    identity = with_identity(agent.system_prompt, agent.name, agent.gender, appearance)
    history = recent_history(conversation.messages) if conversation else []
    limits = (
        {"max_steps": AUTONOMOUS_STEPS, "deadline_seconds": AUTONOMOUS_SECONDS, "checkin_every": CHECKIN_EVERY}
        if agent.autonomous else {}
    )
    run_id, resume, checkpoint, saved_turn, workspace = start_run(session, request, agent, conversation, text)

    if resume is not None:
        budget.carry(job_costs.spent_before(session, run_id))  # its spend is kept: a stop or a crash does not hand it a fresh budget

    snapshots = folders.snapshots_for(agent.id, workspace, run_id)
    in_their_folder = not folders.own(agent.id, workspace)
    system = with_notes(f"{with_autonomy(identity, agent.autonomous, in_their_folder)}\n\n{panel.STANDING}{panel.listed_note(session, agent.id)}", notebook.prompt_block())

    if in_their_folder:
        system = f"{system}\n\n{FOLDER_NOTE.format(name=workspace.name)}"

    if locks.of(workspace):
        system = f"{system}\n\n{locks.told(workspace)}"

    if in_their_folder and (note := looking_note(workspace, request.looking_at)):
        system = f"{system}\n\n{note}"

    if in_their_folder and (note := code_notes.pointed_note(session, workspace, request.context)):
        system = f"{system}\n\n{note}"

    project = code_notes.project_at(session, workspace) if in_their_folder else None

    # What the user removed or changed themselves since this agent last worked here, so it is not put back
    if project is not None and resume is None and (note := changes.since_agent_worked(session, project, agent.id)):
        system = f"{system}\n\n{note}"

    if project is not None and intel.in_use(project):
        system = f"{system}\n\n{intel.AGENT_NOTE}"

    if request.plan_first and resume is None:
        system = f"{system}\n\n{PLAN_FIRST_NOTE}"

    shown_up_to = {"tree": None}  # where the last phase approval left off, so each card shows only what is new since

    engine = session.get_bind()
    # What the user allows "for this job" holds for the whole chat it is in, so they are not asked again with every message.
    # A first message has no chat yet, so it is kept under the run and moved to the chat once that exists
    allowed_for = conversation.id if conversation is not None else run_id

    async def approve(tool, arguments, worker=None):
        """Asks the user, in the name of whoever is asking: the agent, or a helper or builder of its. A phase waiting for
        approval is shown with the files made since the last one, so the user sees the work and not only a summary of it."""
        asking = {"run_id": allowed_for, "worker": worker or agent.name, "engine": engine}

        if tool == "run_command" and (target := pushes.direct_push(arguments.get("command"), workspace)):
            arguments = {**arguments, DIRECT_PUSH: target}  # the card says so, and no earlier yes covers it

        if tool != workflows.TOOL_NAME:
            return await approvals.ask(agent.id, tool, arguments, **asking)

        made = await asyncio.to_thread(snapshots.changed_files, shown_up_to["tree"])
        answer = await approvals.ask(agent.id, tool, {**arguments, **({"made": made} if made else {})}, **asking)

        if answer:
            shown_up_to["tree"] = await asyncio.to_thread(snapshots.tree)

        return answer

    flow = workflow_run(session, request, run_id, workspace, snapshots.changed_lines)

    gates = Gates(
        run_agent, get_provider, agent.model_id, limits_on_helpers, workspace, budget, snapshots, lead=agent.name, goal=text,
        keep=lambda title, content, items: panel.keep_findings(engine, agent.id, title, content, items),
        start=dev_server.start, stop_server=dev_server.forget, copies_folder=folders.copies(agent.id, workspace),
    )

    def keeping(plan):
        """Keeps a job's plan in the panel beside the chat, now and each time it moves, so it is the tool that holds it.
        The plan's quality gates are set here too, and told each time a new phase begins."""
        if plan is not None:
            def moved():
                gates.phase_began()
                panel.keep_plan(engine, agent.id, plan.plan())

            plan.on_change = moved
            plan.judge = gates.judge if agent.autonomous else None
            moved()

        return plan

    keeping(flow)

    def progress(event):
        """What the run reports as it goes. A look at a page is kept for the panel beside the chat as well."""
        if event.get("kind") == "look":
            panel.saw(agent.id, event)
            gates.saw(event)  # the critic is shown what the agent looked at: its references and its own pages

        run.record(event)


    guess = job_costs.estimate_for(session, agent)
    bill = job_costs.begin(session, agent, run_id, budget, guess)  # saved as it grows, so a run cut off part way is still billed
    started = time.monotonic()
    reasoning.chosen.set(agent.reasoning)
    run = runs.start(agent.id)
    run.workflow = flow  # so the page can show which phase the run is in while it works
    gates.progress, gates.stop, gates.approve = progress, run.stop, approve
    gates.had_open = lambda title: panel.has_open(engine, agent.id, title)
    trusted = agent.autonomous and TRUST_AUTONOMOUS
    budget.ask_every = limits_on_helpers["spend_check_dollars"] or None  # the owner is asked before the job spends past each such amount
    pictures = await image_job(session, agent, provider, run_id, limits_on_helpers)
    board, save_board = team_board(session, run_id)
    notes, save_notes = team_notes(session, run_id)
    team = Team(
        limits_on_helpers, run_agent, agent.name, agent.model_id, agent.tools, workspace if agent.autonomous else None, trusted,
        budget, workflow=flow, approve=approve, progress=progress, stop=run.stop,
        board=board, save=save_board, copies=folders.copies(agent.id, workspace), notes=notes, save_notes=save_notes, pictures=pictures,
    )  # only an autonomous agent, which is trusted with long jobs, leads a team
    run.team = team
    helpers = Swarm(
        limits_on_helpers, run_agent, agent.name, agent.model_id, agent.tools, workspace, trusted, budget,
        workflow=flow, snapshots=snapshots, approve=approve,
        progress=progress, stop=run.stop, copies=folders.copies(agent.id, workspace), pictures=pictures,
        models=list_models, on_report=lambda line: panel.keep_report(engine, agent.id, line),
    )
    run.helpers = helpers  # so the page can show each helper's role, task and state while they work

    def adopt(definition):
        """A workflow the agent proposed and the user approved comes into force for this run."""
        run.workflow = keeping(adopt_workflow(session, run_id, definition, workspace, snapshots.changed_lines))

        return run.workflow

    def hold(call):
        """With plan first, a step that would change a file is refused until a workflow is in force for the job."""
        if flow is not None or run.workflow is not None:
            return None

        changes = call.name in MUTATING and not (call.name == "run_command" and read_only((call.arguments or {}).get("command")))

        return PLAN_FIRST_HELD if changes else None

    try:
        # Said once, with the message it arrived with, and not in the standing instructions: there it would still be
        # telling the agent to read a document long after it had, and the agent would read it over and over
        said = f"{said}{panel.changed_note(session, agent.id)}" if resume is None else said

        connected = [tool for owner in owners for tool in await asyncio.to_thread(mcp.tools, session, owner)]  # the tool servers the owner has connected, started if need be

        result = await run_agent(
            said, history, provider, system, agent.tools, notebook, shown, load_portrait(agent.headshot),
            approve=approve,
            progress=progress, stop=run.stop, **limits,
            workspace=workspace, trusted=trusted,
            checkpoint=checkpoint.save, resume=resume, snapshots=snapshots,
            budget=budget, interject=lambda: heard(run),
            extra_tools=[
                *panel.tools(engine, agent.id), *connected,
                recall_output_tool(session.get_bind(), run_id),
                *([] if in_their_folder else [share_file_tool(workspace, agent.id)]),  # in the user's own folder there is nothing to hand over: they have the files
                *(pictures.tools(workspace) if pictures else []),
                *(code_notes.tools(engine, project.id, agent.name, run_id) if project is not None else []),  # in a project: comments on the owner's code, and the project's tests
                *(intel.agent_tools(engine, project.id) if project is not None and intel.in_use(project) else []),  # and what the language servers know of it
                *(git_panel.agent_tools(engine, project.id) if project is not None and (Path(project.path) / ".git").exists() else []),  # git, on a branch of its own
                *(test_tree.agent_tools(engine, project.id) if project is not None and test_tree.in_use(project) else []),  # the project's tests, one at a time
                *(databases.agent_tools(engine, project.id) if project is not None and databases.in_use(project) else []),  # its databases, to read and never change
                *(api_requests.agent_tools(engine, project.id) if project is not None and api_requests.in_use(project) else []),  # the API requests the owner saved
                *(debug.agent_tools(engine, project.id) if project is not None and debug.of(project) is not None else []),  # and where the debugger is stopped, while it is
                *(git_host.agent_tools(engine, project.id) if project is not None and git_host.program() else []),  # and putting the project on GitHub, as the owner, when they say yes
            ],
            workflow=flow, swarm=helpers, team=team, adopt=adopt if (agent.autonomous or request.plan_first) and flow is None else None,
            hold=hold if request.plan_first else None,
        )
    except BaseException:
        give_up(session, run_id)
        raise
    finally:
        runs.finish(agent.id, run); approvals.forget(allowed_for)
        await asyncio.to_thread(close_job, snapshots)

    run.report(agent.name, result)
    budget.report(agent.name)
    cost = job_costs.record(session, agent, run_id, result, budget, time.monotonic() - started, guess, bill)

    image = save_chat_image(result.image) if result.image else None

    if conversation is None:
        conversation = Conversation(agent_id=agent.id, title=title_for(asked))
        session.add(conversation)
        session.flush()
        approvals.carry(run_id, conversation.id, engine)

    conversation.adult = bool(conversation.adult or adult)  # once any of it was written with adult content allowed, the whole chat is kept from other models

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
        "workflow": run.workflow.state() if run.workflow else None,
        "team": team.state(),
        "helpers": helpers.state(),
    }
