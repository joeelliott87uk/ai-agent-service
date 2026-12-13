"""Swarm delegation: an agent that sees a job is more than one agent should carry recruits a helper for part of it.
A helper is a second agent with its own role and, if wanted, its own model. It works in its own copy of the workspace
and its changes are brought back when it finishes, so helpers recruited in the same turn work at the same time. The
owner can have helpers share the workspace instead, one at a time. All of it is under limits the owner sets: how many helpers a job may have, how deep helpers may recruit helpers, what a
helper may spend, and whether the owner is asked first. Every limit is a setting. The code holds only the defaults."""
import asyncio
import shutil
import uuid
from pathlib import Path

from sqlalchemy import select

from app.persistence.models import Setting, now
from app.providers import registry
from app.runtime import copies, pricing
from app.runtime.pricing import Budget
from app.runtime.types import Tool

TOOL_NAME = "recruit_helper"
SETTING = "swarm"
DEFAULTS = {
    "enabled": True,  # whether agents may recruit helpers at all
    "confirm": True,  # whether the owner is asked before each helper starts
    "max_helpers": 3,  # helpers one job may recruit in total, at every depth
    "max_depth": 1,  # 1: only the main agent recruits. 2: its helpers may recruit too, and so on
    "helper_budget_dollars": 2.0,  # the most one helper may spend. It also never exceeds what the job has left
    "helper_steps": 40,  # the most steps one helper may take
    "team_enabled": True,  # whether an autonomous agent may lead a team: builders in their own workspaces, each passed by a checker
    "max_parts": 6,  # parts one job may hand to builders
    "check_rounds": 2,  # how many tries a builder gets to pass the checker
    "builders_at_once": 3,  # how many parts are built at the same time. 1 builds them one after another
    "spend_check_dollars": 0.0,  # ask the owner before a job carries on, each time it has spent this much more. 0 never asks
    "images_without_asking": 1,  # how many images a job may make before it has to propose a number and have it approved
    "image_model": "",  # the model that makes a job's images. Empty means the default one, gemini-nano-banana-2.1
    "helper_own_workspace": True,  # a helper works in its own copy and its changes are brought back, so helpers can work at the same time
    "checker_model": "",  # the model that checks every part. Empty means the model that built the part
}
HELPER_TIMEOUT_SECONDS = 60 * 60


def load(session, owner_id):
    """The owner's swarm settings, with the default for anything they have not set."""
    owned = Setting.owner_id.is_(None) if owner_id is None else Setting.owner_id == owner_id
    saved = session.scalar(select(Setting).where(owned, Setting.name == SETTING))

    return {**DEFAULTS, **{key: value for key, value in (saved.value if saved else {}).items() if key in DEFAULTS}}


def save(session, owner_id, values):
    owned = Setting.owner_id.is_(None) if owner_id is None else Setting.owner_id == owner_id
    saved = session.scalar(select(Setting).where(owned, Setting.name == SETTING))

    if saved is None:
        saved = Setting(owner_id=owner_id, name=SETTING, value={})
        session.add(saved)

    saved.value = {key: values[key] for key in DEFAULTS if key in values}
    saved.updated_at = now()
    session.commit()

    return load(session, owner_id)


def inherited(workflow):
    """What every agent working under another is told about the job it has joined: its scope, its change limit and the
    phase in hand. It is how a helper or a builder is kept on the plan instead of wandering off it."""
    if workflow is None:
        return ""

    text = ""

    if workflow.scope:
        text += f"\n\nScope of the job, which you must stay inside: {workflow.scope}"

    if workflow.limit:
        text += f"\n\nThe whole job may add and remove at most {workflow.limit} lines in total. Make the smallest change that does your task."

    if not workflow.finished:
        text += f"\n\nThe job follows a workflow, and you are helping with this phase only. Do not do the work of any other phase.\n{workflow.brief()}"

    return text


class Swarm:
    def __init__(
        self, settings, run_agent, parent_name, model_id, allowed_tools, workspace, trusted, budget, workflow=None, snapshots=None,
        approve=None, progress=None, stop=None, depth=0, spawned=None, get_provider=None, copies=None, merging=None, pictures=None,
    ):
        self.settings = settings
        self.run_agent = run_agent
        self.parent_name = parent_name
        self.model_id = model_id
        self.allowed_tools = allowed_tools
        self.workspace = workspace
        self.trusted = trusted
        self.budget = budget
        self.workflow = workflow
        self.snapshots = snapshots
        self.approve = approve
        self.progress = progress
        self.stop = stop
        self.depth = depth
        self.spawned = spawned if spawned is not None else [0]  # shared by the whole job, however deep the helpers go
        self.get_provider = get_provider or registry.get_provider
        self.copies = Path(copies) if copies else None  # where helpers' copies are made. Beside the workspace unless told otherwise
        self.merging = merging or asyncio.Lock()  # one helper's work at a time is brought back
        self.pictures = pictures  # the job's images and how many are left. Helpers draw on the same count

    @property
    def may_recruit(self):
        return bool(self.settings["enabled"]) and self.depth < self.settings["max_depth"] and self.settings["max_helpers"] > 0

    @property
    def own_copy(self):
        return bool(self.settings.get("helper_own_workspace")) and self.workspace is not None

    def needs_approval(self, arguments):
        return bool(self.settings["confirm"])

    def helper_system(self, role):
        """What a helper is told. It inherits the scope of the job and the phase in hand, so it cannot wander off the plan."""
        text = (
            f"You are a helper agent recruited by {self.parent_name} for one part of a larger job. Your role: {role}.\n"
            f"Do only the task you are given, in {'your own copy of the project' if self.own_copy else 'the shared workspace'}, and start nothing else. "
            "When you are done, reply with a short report: what you did, which files you changed, and anything left unfinished."
        )

        return text + inherited(self.workflow)

    async def recruit(self, role, task, model):
        limit = self.settings["max_helpers"]

        if self.spawned[0] >= limit:
            return f"Error: this job has already recruited its {limit} helper{'s' if limit != 1 else ''}, which is the most allowed. Do the rest yourself."

        self.spawned[0] += 1  # taken at once, so helpers recruited in the same moment cannot go over the limit together
        model_id = model.strip() or self.model_id

        try:
            provider = await self.get_provider(model_id)
        except ValueError as error:
            self.spawned[0] -= 1

            return f"Error: {error}. Leave model empty to give the helper your own model."

        cap = float(self.settings["helper_budget_dollars"])

        if self.budget.limit is not None:
            cap = min(cap, self.budget.limit - self.budget.spent)

        if cap <= 0:
            self.spawned[0] -= 1

            return "Error: the job has no money left for a helper."

        child = Budget(model_id, cap)
        copy = None
        token = pricing.current_budget.set(child)  # what the helper buys is on its own meter, then added to the job below

        try:
            place, before = self.workspace, None

            if self.own_copy:
                copy = place = (self.copies or Path(self.workspace).parent / ".team") / f"{Path(self.workspace).name}-helper-{uuid.uuid4().hex[:8]}"
                before = await asyncio.to_thread(copies.make, self.workspace, copy)

            deeper = Swarm(
                self.settings, self.run_agent, f"{self.parent_name}'s {role}", model_id, self.allowed_tools, place, self.trusted, child,
                self.workflow, None if copy else self.snapshots, self.approve, self.progress, self.stop, self.depth + 1, self.spawned, self.get_provider,
                self.copies, None if copy else self.merging, self.pictures,
            )
            result = await self.run_agent(
                task, provider=provider, system=self.helper_system(role), allowed_tools=self.allowed_tools, workspace=place,
                trusted=self.trusted, approve=self.approve, progress=self.progress, stop=self.stop, max_steps=self.settings["helper_steps"],
                snapshots=None if copy else self.snapshots, budget=child, swarm=deeper,
                extra_tools=self.pictures.tools(place) if self.pictures else None,
            )
            how = f"stopped early ({result.stop_reason})" if result.stopped_early else "finished"
            report = f"Helper ({role}, {model_id}) {how} after {len(result.steps)} steps, costing ${child.spent:.4f}."

            if copy:
                report += f" {await self.bring_back(role, copy, before)}"

            report += f"\n\n{result.text or '(it gave no report)'}"
        except Exception as error:
            report = f"Error: the helper ({role}) failed: {error}"
        finally:
            pricing.current_budget.reset(token)
            self.budget.add_extra("helpers", child.spent, child.estimated)

            if copy:
                await asyncio.to_thread(shutil.rmtree, copy, True)

        return report

    async def bring_back(self, role, copy, before):
        """Brings a helper's changes from its copy into the workspace it was recruited from, and says in a sentence what happened."""
        async with self.merging:
            if self.snapshots is not None:
                await asyncio.to_thread(self.snapshots.take, f"bringing in the {role}'s work")  # so the helper's changes can be taken back like any other step

            merged, problem, _ = await asyncio.to_thread(copies.merge_into, self.workspace, copy, before, None, "the helper was working")

        if problem:
            return f"Its changes were NOT brought into your workspace, because {problem}. Nothing of its work is there: do that part again or do it yourself."

        return f"It changed {', '.join(merged)}, now in your workspace." if merged else "It changed no files."

    def tool(self):
        left = self.settings["max_helpers"] - self.spawned[0]

        return Tool(
            name=TOOL_NAME,
            description=(
                "Recruit a helper agent for one part of the job, when the job is more than you should carry alone or a part needs a specialist. "
                + (
                    "The helper works in its own copy of your workspace, and what it changes is brought back when it finishes. To have helpers work at the "
                    "same time, recruit them in the same turn, and give them tasks that do not change the same files. "
                    if self.own_copy else "The helper works in your workspace and reports back when it is done. "
                )
                + "Give it one clear, self-contained task: it does not see this conversation. "
                f"Do not use this for a small job. Up to {left} helper{'s' if left != 1 else ''} may still be recruited for this job"
                + (", and the user is asked before each one starts." if self.settings["confirm"] else ".")
            ),
            parameters={
                "type": "object",
                "properties": {
                    "role": {"type": "string", "description": "The helper's speciality in a few words, for example: test writer."},
                    "task": {"type": "string", "description": "Everything the helper needs to know to do its part: what to do, where, and what done looks like."},
                    "model": {"type": "string", "description": "Leave this empty, which gives the helper your own model. Name a model only when the user asked for one."},
                },
                "required": ["role", "task", "model"],
                "additionalProperties": False,
            },
            function=self.recruit,
            timeout=HELPER_TIMEOUT_SECONDS,
            needs_approval=self.needs_approval,
            parallel=self.own_copy,  # in copies of their own, helpers cannot get in each other's way
        )
