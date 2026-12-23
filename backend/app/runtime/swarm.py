"""Swarm delegation: an agent that sees a job is more than one agent should carry recruits a helper for part of it.
A helper is a second agent with its own role and, if wanted, its own model. It works in its own copy of the workspace
and its changes are brought back when it finishes, so helpers recruited in the same turn work at the same time. The
owner can have helpers share the workspace instead, one at a time. All of it is under limits the owner sets: how many helpers a job may have, how deep helpers may recruit helpers, what a
helper may spend, and whether the owner is asked first. Every limit is a setting. The code holds only the defaults."""
import asyncio
import logging
import os
import time
import uuid
from pathlib import Path

from sqlalchemy import select

from app.persistence.models import Setting, now
from app.providers import registry
from app.runtime import copies, pricing, runs
from app.runtime import reasoning as thinking
from app.runtime.approvals import asked_by
from app.runtime.pricing import Budget
from app.runtime.types import Tool

LOG = logging.getLogger("uvicorn.error")
TOOL_NAME = "recruit_helper"
REPORTS_TOOL = "helper_reports"
SHOWN = ("name", "role", "task", "model", "reasoning", "state", "steps", "doing", "detail", "report", "dollars", "files", "background")  # what the page is sent of a helper's line
SETTING = "swarm"


def job_budget_default():
    """JOB_BUDGET_DOLLARS in .env, or 20. It is only the starting value: the settings page changes it, and a job can be given its own."""
    try:
        return max(float(os.getenv("JOB_BUDGET_DOLLARS", "").strip()), 0.01)
    except ValueError:
        return 20.0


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
    "job_budget_dollars": job_budget_default(),  # the most one autonomous job may spend unless a budget is set for that job. It stops there and can be carried on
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
        board=None, models=None, on_report=None,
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
        self.board = board if board is not None else []  # every helper of the job, shared however deep they go, for the user to watch
        self.running = {}  # the helpers this agent recruited without waiting for them, by name
        self.models = models  # lists the models there are, asked only when a helper was given a name that is not one
        self.on_report = on_report  # called with a helper's line when it finishes, so its whole report is kept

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

    def entry(self, role, task, model_id, level):
        """A helper's line on the board: who it is, what it was asked to do, and how it stands. Kept up to date as it works."""
        name, number = f"{self.parent_name}'s {role}", 1

        while any(line["name"] == name for line in self.board):  # two helpers in the same role are told apart
            number += 1
            name = f"{self.parent_name}'s {role} {number}"

        line = {
            "name": name, "role": role, "task": task, "model": model_id, "reasoning": level or None, "state": "working", "steps": 0,
            "doing": None, "detail": None, "report": None, "dollars": 0.0, "files": [], "background": False, "began": time.monotonic(), "ended": None,
        }
        self.board.append(line)

        return line

    def state(self):
        """The board as the page shows it: every helper of the job, however deep, with how long each has worked."""
        return [
            {**{key: line[key] for key in SHOWN}, "seconds": int((line["ended"] or time.monotonic()) - line["began"])}
            for line in self.board
        ]

    def told_by(self, line):
        """What a helper reports as it works goes on under its own name, and keeps its line on the board up to date."""
        def told(event):
            if event.get("worker") is None:  # a helper's own helper already carries its own name
                if event.get("kind") == "tool":
                    line["steps"] += 1
                    line["doing"], line["detail"] = event.get("name"), runs.detail_for(event.get("name"), event.get("arguments"))
                elif event.get("kind") == "result":
                    line["doing"] = line["detail"] = None

            if self.progress is not None:
                self.progress({**event, "worker": event.get("worker") or line["name"]})

        return told

    async def recruit(self, role, task, model, reasoning="", background=False):
        limit = self.settings["max_helpers"]

        if self.spawned[0] >= limit:
            return f"Error: this job has already recruited its {limit} helper{'s' if limit != 1 else ''}, which is the most allowed. Do the rest yourself."

        self.spawned[0] += 1  # taken at once, so helpers recruited in the same moment cannot go over the limit together
        model_id = (model or "").strip() or self.model_id
        level = (reasoning or "").strip().lower()

        try:
            provider = await self.get_provider(model_id)
        except ValueError as error:
            self.spawned[0] -= 1

            return f"Error: {error}. Leave model empty to give the helper your own model.{await self.known_models()}"

        cap = float(self.settings["helper_budget_dollars"])

        if self.budget.limit is not None:
            cap = min(cap, self.budget.limit - self.budget.total)

        if cap <= 0:
            self.spawned[0] -= 1

            return "Error: the job has no money left for a helper."

        line = self.entry(role, task, model_id, level)
        work = self.work(line, provider, Budget(model_id, cap))

        if not background:
            return await work

        line["background"] = True
        self.running[line["name"]] = asyncio.create_task(work)  # it has its own meter and its own reasoning setting from here, apart from the lead's

        return (
            f"{line['name']} has started and works while you carry on. Do not wait for it: get on with your own part. "
            f"Call {REPORTS_TOOL} when you want its report. "
            + ("Its changes are brought into your workspace when it finishes, and merged with yours where you both changed a file." if self.own_copy else "It works in your workspace, so keep out of the files you gave it.")
        )

    async def known_models(self):
        """The models a helper could be given, said only when a name was wrong, so the list is not sent with every step."""
        if self.models is None:
            return ""

        try:
            ids = [model.id for model in await self.models("chat")]
        except Exception:
            return ""

        return f" Models there are: {', '.join(ids[:40])}." if ids else ""

    async def work(self, line, provider, child):
        """One helper's whole job: its run, bringing its changes back, and its report. Never raises: a helper that fails says so in its report."""
        role, model_id, copy = line["role"], line["model"], None
        token = pricing.current_budget.set(child)  # what the helper buys is on its own meter, then added to the job below
        level = thinking.chosen.set(line["reasoning"]) if line["reasoning"] else None

        try:
            place, before = self.workspace, None

            if self.own_copy:
                copy = place = (self.copies or Path(self.workspace).parent / ".team") / f"{Path(self.workspace).name}-helper-{uuid.uuid4().hex[:8]}"
                before = await asyncio.to_thread(copies.make, self.workspace, copy, True)

            told = self.told_by(line)
            deeper = Swarm(
                self.settings, self.run_agent, line["name"], model_id, self.allowed_tools, place, self.trusted, child,
                self.workflow, None if copy else self.snapshots, self.approve, told, self.stop, self.depth + 1, self.spawned, self.get_provider,
                self.copies, None if copy else self.merging, self.pictures, board=self.board, models=self.models, on_report=self.on_report,
            )
            result = await self.run_agent(
                line["task"], provider=provider, system=self.helper_system(role), allowed_tools=self.allowed_tools, workspace=place,
                trusted=self.trusted, approve=asked_by(self.approve, line["name"]), progress=told, stop=self.stop, max_steps=self.settings["helper_steps"],
                snapshots=None if copy else self.snapshots, budget=child, swarm=deeper,
                extra_tools=self.pictures.tools(place) if self.pictures else None,
            )
            how = f"stopped early ({result.stop_reason})" if result.stopped_early else "finished"
            line["state"] = "stopped" if result.stopped_early else "finished"
            report = f"Helper ({role}, {model_id}{', reasoning ' + line['reasoning'] if line['reasoning'] else ''}) {how} after {len(result.steps)} steps, costing ${child.spent:.4f}."

            if copy:
                report += f" {await self.bring_back(line, copy, before)}"

            report += f"\n\n{result.text or '(it gave no report)'}"
        except asyncio.CancelledError:
            line["state"], report = "stopped", f"The helper ({role}) was stopped before it finished, and nothing of its work was brought in."

            raise
        except Exception as error:
            line["state"], report = "failed", f"Error: the helper ({role}) failed: {error}"
        finally:
            pricing.current_budget.reset(token)

            if level is not None:
                thinking.chosen.reset(level)

            self.budget.add_extra("helpers", child.spent, child.estimated)
            line.update(report=report, dollars=round(child.spent, 6), ended=time.monotonic(), doing=None, detail=None)

            if copy:
                await asyncio.to_thread(copies.discard, copy)

            if self.on_report is not None:
                try:
                    self.on_report(dict(line))  # kept where the user can read the whole of it, after the job as well as during it
                except Exception:
                    LOG.exception("Could not keep a helper's report")

        return report

    async def bring_back(self, line, copy, before):
        """Brings a helper's changes from its copy into the workspace it was recruited from, and says in a sentence what happened.
        The workspace may have moved on meanwhile, since the lead and other helpers keep working: both sides' changes are kept."""
        async with self.merging:
            if self.snapshots is not None:
                await asyncio.to_thread(self.snapshots.take, f"bringing in the {line['role']}'s work")  # so the helper's changes can be taken back like any other step

            brought, combined, beside = await asyncio.to_thread(copies.merge_both, self.workspace, copy, before, line["name"])

        line["files"] = sorted([*brought, *combined])
        said = [f"It changed {', '.join(line['files'])}, now in your workspace." if line["files"] else "It changed no files."]

        if combined:
            said.append(f"Somebody else had changed {', '.join(combined)} meanwhile: both sets of changes are in the file now, so read it over and run the checks.")

        if beside:
            said[0] = said[0] if line["files"] else "None of its changes could go straight in."
            said.append(
                "It and somebody else changed the same lines of "
                + ", ".join(f"{path} (its version is saved as {kept})" for path, kept in beside)
                + ". Your workspace has the other version. Fold in what is needed from its version, then delete that saved file."
            )

        return " ".join(said)

    async def reports(self, wait=True):
        """The reports of the helpers working in the background that have finished since the lead last looked."""
        if wait and self.running:
            await asyncio.gather(*self.running.values(), return_exceptions=True)

        finished = [name for name, task in self.running.items() if task.done()]
        said = []

        for name in finished:
            task = self.running.pop(name)
            said.append(f"[{name}]\n{'It was stopped before it finished.' if task.cancelled() else task.result()}")

        text = "\n\n---\n\n".join(said) or "No helper has finished since you last looked."

        return f"{text}\n\nStill working: {', '.join(self.running)}." if self.running else text

    async def close(self, patience=30):
        """Called when the lead's run ends for any reason. Helpers still working are given a moment to notice a stop and
        bring their work in, then ended, so none is left running with nobody to report to."""
        waiting = [task for task in self.running.values() if not task.done()]

        if not waiting:
            return

        _, late = await asyncio.wait(waiting, timeout=patience)

        for task in late:
            task.cancel()

        await asyncio.gather(*late, return_exceptions=True)

    def tools(self):
        """What a lead is given: the way to recruit, and the way to read the reports of helpers it did not wait for."""
        return [self.tool(), Tool(
            name=REPORTS_TOOL,
            description=(
                "Read the reports of helpers you recruited in the background. With wait false you get those that have finished since you last looked and "
                "are told who is still working. With wait true it waits until every one of them has finished. Before your final answer, collect them all."
            ),
            parameters={
                "type": "object",
                "properties": {"wait": {"type": "boolean", "description": "True to wait for every helper still working. False to look and carry on."}},
                "required": ["wait"],
                "additionalProperties": False,
            },
            function=self.reports,
            timeout=HELPER_TIMEOUT_SECONDS,
        )]

    def tool(self):
        left = self.settings["max_helpers"] - self.spawned[0]

        return Tool(
            name=TOOL_NAME,
            description=(
                "Recruit a helper agent for one part of a job that has several parts which can be worked on at the same time. "
                "A helper costs more than doing the work yourself: it starts knowing nothing of this conversation or of what you have already found, and has to find its way again. "
                "So do the work yourself whenever it is one line of work, however long, and never hand a helper the whole task or the part you would otherwise be doing. "
                "Recruit only when you will be working on another part meanwhile: set background to true and get on with your own part. "
                + (
                    "The helper works in its own copy of your workspace, and what it changes is brought back when it finishes. Where it and somebody else "
                    "changed the same file, both sets of changes are kept. To have helpers work at the same time, recruit them in the same turn. "
                    if self.own_copy else "The helper works in your workspace and reports back when it is done. "
                )
                + "Give it one clear, self-contained task: it does not see this conversation. "
                f"Do not use this for a small job, or because a job is hard. Up to {left} helper{'s' if left != 1 else ''} may still be recruited for this job"
                + (", and the user is asked before each one starts." if self.settings["confirm"] else ".")
            ),
            parameters={
                "type": "object",
                "properties": {
                    "role": {"type": "string", "description": "The helper's speciality in a few words, for example: test writer."},
                    "task": {"type": "string", "description": "Everything the helper needs to know to do its part: what to do, where, and what done looks like."},
                    "model": {"type": "string", "description": "Leave this empty, which gives the helper your own model. Name another model when the user asked for one, or a stronger one for a part that is hard. If the name is not known you are told which there are."},
                    "reasoning": {"type": "string", "enum": ["", "low", "medium", "high"], "description": "How hard the helper thinks. Empty for the usual. Set high for a part that needs careful thought, such as a design or a difficult bug."},
                    "background": {"type": "boolean", "description": f"True to carry on with your own work while the helper works: you get its report later with {REPORTS_TOOL}. False to wait here for its report."},
                },
                "required": ["role", "task", "model", "reasoning", "background"],
                "additionalProperties": False,
            },
            function=self.recruit,
            timeout=HELPER_TIMEOUT_SECONDS,
            needs_approval=self.needs_approval,
            parallel=self.own_copy,  # in copies of their own, helpers cannot get in each other's way
        )
