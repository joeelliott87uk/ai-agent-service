"""A team on one job. The agent the user is talking to is the lead: it splits the job into parts and hands each one to a
builder. A builder works in its own copy of the project, so nothing it does can touch the real workspace or another
part. When it reports back, an optional check command is run and a checker agent reviews the work. Only a part the
checker passes is merged into the real workspace, and only the files that part claimed: a file is claimed by one part
at a time, and a file somebody else changed in the meantime is never overwritten. The task board says how every part
stands, and is saved with the run. Parts the lead assigns in the same turn are built at the same time, up to the number the
owner allows, and each is merged on its own as it passes.

A part keeps its own saved state beside its copy: every step its builder has taken, and snapshots of its files. A part
that is cut off, by a restart or by the user stopping the job, keeps its copy, and when the lead assigns it again under
the same name its builder carries on from the step it had reached instead of starting the part again."""
import asyncio
import json
import logging
import re
import shutil
import uuid
from pathlib import Path

from app.providers import registry
from app.runtime import checkpoints, locks, pricing
from app.runtime.approvals import asked_by
from app.runtime.copies import LEFT_OUT, hashes, merge_into
from app.runtime.pricing import Budget
from app.runtime.snapshots import Snapshots
from app.runtime.swarm import inherited
from app.runtime.types import Tool
from app.tools import sandbox_tools

ASSIGN_TOOL = "assign_part"
BOARD_TOOL = "team_board"
NOTE_TOOL = "team_note"
NEEDS = re.compile(r"^NEEDS:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
WIDEN = "Assign it again with the same name and those files added to its list, and its builder carries on in the same copy with nothing lost. Or make that change yourself first, then assign it again."
MAX_NOTES = 60
NOTE_CHARS = 600
VERDICT = re.compile(r"VERDICT:\s*(PASS|FAIL)\b[:\s]*(.*)", re.IGNORECASE)
CHECK_SECONDS = 600
PART_TIMEOUT_SECONDS = 2 * 60 * 60
OPEN = ("building", "checking")  # a part in one of these states still holds its files
WAITING = ("interrupted", "blocked")  # a part in one of these states is not being worked on, but keeps its copy so it can be carried on
CUT_OFF = "The run stopped before this part was finished. Nothing of it was merged."
CARRY_ON = "Assign it again with the same name and its builder carries on from where it stopped."
LOG = logging.getLogger("uvicorn.error")


def sweep(agents_folder, keep=()):
    """Removes builders' copies, and what was saved beside them, that no run can use any more. Called when the server
    starts, when no team can be at work. The copies named in keep belong to parts that can still be carried on, and are
    left alone. Returns how many copies were removed."""
    left = Path(agents_folder) / ".team"
    keep = set(keep)
    removed = 0

    for path in list(left.iterdir()) if left.is_dir() else []:
        copy = path.name.split(".")[0]  # a copy's saved state and snapshots are named after it: <copy>.json, <copy>.snapshots

        if copy in keep:
            continue

        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            removed += path.name == copy
        else:
            path.unlink(missing_ok=True)

    return removed


def unfinished_copies(boards):
    """The copies that parts of these task boards can still carry on in."""
    return {part["copy"] for board in boards for part in board or [] if part.get("copy") and part["status"] in (*OPEN, *WAITING)}


def claimed(path, files):
    """Whether a path is one a part said it would change. A claim is a file, or a folder written with a slash on the end."""
    return any(path == claim or (claim.endswith("/") and path.startswith(claim)) for claim in files)


def overlap(mine, theirs):
    return sorted({a for a in mine for b in theirs if a == b or (b.endswith("/") and a.startswith(b)) or (a.endswith("/") and b.startswith(a))})


def verdict_of(text):
    """(passed, what must be fixed) from a checker's reply. No clear verdict is a fail: a part is never merged on a maybe."""
    found = VERDICT.findall(text or "")

    if not found:
        return False, "the checker gave no verdict"

    word, reason = found[-1]

    return word.upper() == "PASS", reason.strip() or ("" if word.upper() == "PASS" else "the checker gave no reason")


class Team:
    def __init__(
        self, settings, run_agent, lead_name, model_id, allowed_tools, workspace, trusted, budget, workflow=None, approve=None,
        progress=None, stop=None, get_provider=None, board=None, save=None, run_command=sandbox_tools.run_command, copies=None,
        notes=None, save_notes=None, pictures=None,
    ):
        self.settings = settings
        self.run_agent = run_agent
        self.lead_name = lead_name
        self.model_id = model_id
        self.allowed_tools = allowed_tools
        self.workspace = Path(workspace) if workspace is not None else None
        self.copies = Path(copies) if copies else None  # where builders' copies are made. Beside the workspace unless told otherwise
        self.trusted = trusted
        self.budget = budget
        self.workflow = workflow
        self.approve = approve
        self.progress = progress
        self.stop = stop
        self.get_provider = get_provider or registry.get_provider
        self.parts = [dict(part) for part in board or []]
        self.save = save
        self.notes = [dict(note) for note in notes or []]  # one set of project notes that the lead, every builder and the checker read and add to
        self.save_notes = save_notes
        self.pictures = pictures  # the job's images and how many are left. Builders draw on the same count as the lead
        self.run_command = run_command
        self.booking = asyncio.Lock()  # one part at a time is checked against the board and put on it
        self.merging = asyncio.Lock()  # one part at a time is merged into the real workspace
        self.seats = asyncio.Semaphore(max(1, int(settings["builders_at_once"])))
        self.reserved = 0.0  # money promised to parts that are still being built

        for part in self.parts:  # a part that was being built when the run stopped was never merged, so it is free to be assigned again
            if part["status"] in (*OPEN, "interrupted"):
                part.update(status="interrupted", note=f"{CUT_OFF} {CARRY_ON}" if self.saved(part) else CUT_OFF)
            elif part["status"] == "blocked" and not self.saved(part):
                part.update(status="interrupted", note=CUT_OFF)  # its copy has gone, so there is nothing to widen: it starts again

    @property
    def may_assign(self):
        return bool(self.settings["team_enabled"]) and self.workspace is not None

    def needs_approval(self, arguments):
        return bool(self.settings["confirm"])

    def state(self):
        return [{key: part[key] for key in ("name", "status", "files", "model", "note", "dollars")} for part in self.parts]

    def board(self):
        if not self.parts:
            return "The task board is empty: no part has been assigned yet."

        return "\n".join(
            f"- {part['name']}: {part['status']} ({', '.join(part['files'])}){' - ' + part['note'] if part['note'] else ''}" for part in self.parts
        ) + self.notes_block()

    # --- the project notes the whole team shares ---

    def notes_block(self):
        if not self.notes:
            return ""

        return "\n\nProject notes shared by the team:\n" + "\n".join(f"- ({note['by']}) {note['text']}" for note in self.notes)

    def add_note(self, by, text):
        text = " ".join((text or "").split())[:NOTE_CHARS]

        if not text:
            return "Error: a note needs some text."

        self.notes = [*self.notes, {"by": by, "text": text}][-MAX_NOTES:]

        if self.save_notes is not None:
            self.save_notes(self.notes)

        return "Noted. Everyone on the team sees it from their next step."

    def note_tool(self, by, permission=None):
        return Tool(
            name=NOTE_TOOL,
            description=(
                "Add a line to the project notes the whole team shares: the lead, every builder and the checker. Use it for what the others need to know and "
                "could not work out alone, such as a decision, a name everyone must use, or something that turned out not to work. Not for progress reports."
            ),
            parameters={"type": "object", "properties": {"text": {"type": "string", "description": "One short note."}}, "required": ["text"], "additionalProperties": False},
            function=lambda text: self.add_note(by, text),
            permission=permission,  # a builder or checker may note whatever it may read
        )

    def record(self):
        """The board as it is saved with the run: what the page is shown, and where each unfinished part's copy is."""
        return [{**shown, **({"copy": part["copy"]} if part.get("copy") else {})} for shown, part in zip(self.state(), self.parts)]

    def keep(self):
        if self.save is not None:
            self.save(self.record())

    def say(self, text):
        if self.progress is not None:
            try:
                self.progress({"kind": "say", "text": text})
            except Exception:
                pass

    def system(self, role, part):
        if role == "builder":
            text = (
                f"You are a builder on a team led by {self.lead_name}. Your part of the job is called \"{part['name']}\".\n"
                "You work in your own copy of the project, so nothing you do can break anyone else's work. "
                f"Only these are yours to change: {', '.join(part['files'])}. Do not change any other file.\n"
                "If your part cannot be done properly without a change outside those files, because of a bug there or something missing, do not work around it "
                "and do not make the change. Stop, and end your reply with one line in exactly this form, naming the files and the reason:\n"
                "NEEDS: path/one.py, path/two.py: why they must change\n"
                "The lead then decides. Otherwise do the whole of your part and check it yourself, then reply with a short report: what you did, which files "
                "you changed, and anything unfinished."
            )
        else:
            text = (
                f"You are the checker on a team led by {self.lead_name}. A builder has finished the part called \"{part['name']}\", "
                "and it is merged into the project only if you pass it.\n"
                "Read what the builder changed and judge it against the task you are given. Do not change any file. Be strict: a part that does not do "
                "its task, or breaks something, fails.\n"
                "End your reply with exactly one of these lines:\nVERDICT: PASS\nVERDICT: FAIL: what must be fixed"
            )

        return text + inherited(self.workflow) + self.notes_block()

    async def model_for(self, role, part):
        """The model an agent of the team uses. The checker has its own when the owner has set one, so a strong model can check a cheap builder."""
        wanted = (self.settings.get("checker_model") or "").strip() if role == "checker" else ""

        if wanted:
            try:
                return wanted, await self.get_provider(wanted)
            except ValueError:
                self.say(f"The checker's model, {wanted}, is not available, so the builder's model checks {part['name']}")

        return part["model"], await self.get_provider(part["model"])

    async def work(self, role, part, message, workspace, cap, tools, **saving):
        """One agent of the team at work. What it spends is metered on its own and then put on the job's bill."""
        model_id, provider = await self.model_for(role, part)
        child = Budget(model_id, cap)
        token = pricing.current_budget.set(child)

        try:
            return await self.run_agent(
                message, provider=provider, system=self.system(role, part), allowed_tools=tools, workspace=workspace, trusted=self.trusted,
                approve=asked_by(self.approve, f"The {role} of {part['name']}"), progress=self.progress, stop=self.stop, max_steps=self.settings["helper_steps"], budget=child,
                extra_tools=[self.note_tool(f"{role} of {part['name']}", "read_file"), *(self.pictures.tools(workspace) if self.pictures else [])], **saving,
            )
        finally:
            pricing.current_budget.reset(token)
            self.budget.add_extra("team", child.spent, child.estimated)
            part["dollars"] = round(part["dollars"] + child.spent, 6)

    def cap(self, holding=0.0):
        """The most one more agent of the team may spend. With several parts being built at once, the money already promised
        to the others is left alone, so together they cannot take the job past its limit. A part passes in what it holds itself."""
        cap = float(self.settings["helper_budget_dollars"])

        return cap if self.budget.limit is None else min(cap, self.budget.limit - self.budget.spent - (self.reserved - holding))

    def merge(self, part, copy, before):
        """Brings a passed part into the real workspace, or refuses the whole of it. Returns (merged files, why not, files outside its claim)."""
        return merge_into(self.workspace, copy, before, lambda path: claimed(path, part["files"]), "the part was being built")

    async def book(self, name, task, files, model):
        """Checks a new part against the board and puts it on, as one step, so two parts assigned in the same moment can
        never both claim a file. Returns (the part, the money held for it) or (None, why not)."""
        async with self.booking:
            if any(part["name"] == name and part["status"] in (*OPEN, "merged") for part in self.parts):
                return None, f"Error: there is already a part called {name}."

            if len([part for part in self.parts if part["status"] not in WAITING and part["name"] != name]) >= self.settings["max_parts"]:
                return None, f"Error: this job has used its {self.settings['max_parts']} parts, which is the most allowed. Do the rest yourself."

            for other in self.parts:
                if other["status"] in OPEN and (taken := overlap(files, other["files"])):
                    return None, f"Error: {', '.join(taken)} is claimed by the part {other['name']}, which is not finished. A file belongs to one part at a time."

            model_id = model.strip() or self.model_id

            try:
                await self.get_provider(model_id)
            except ValueError as error:
                return None, f"Error: {error}. Leave model empty to give the builder your own model."

            held = self.cap()

            if held <= 0:
                return None, "Error: the job has no money left for another part."

            part = {"name": name, "task": task, "files": files, "model": model_id, "status": "building", "note": "", "dollars": 0.0}
            earlier = next((other for other in self.parts if other["name"] == name), None)

            if earlier is not None and self.saved(earlier):  # the same part, cut off earlier: it carries on in its copy, with what it has spent so far
                part.update(copy=earlier["copy"], dollars=earlier["dollars"])

            self.parts = [other for other in self.parts if other["name"] != name] + [part]
            self.reserved += held
            self.keep()

            return part, held

    async def assign(self, name, task, files, model, check):
        name, files = name.strip(), [claim.strip().replace("\\", "/").lstrip("./") for claim in files if claim.strip()]

        if not name or not files:
            return "Error: a part needs a name and at least one file or folder that is its to change."

        part, held = await self.book(name, task, files, model)

        if part is None:
            return held

        try:
            if self.seats.locked():
                part["note"] = "Waiting for a free builder"
                self.keep()

            async with self.seats:
                part["note"] = ""

                return await self.build(part, check, held)
        finally:
            self.reserved -= held

    # --- what a part saves beside its copy, so it can be carried on ---

    def folder(self):
        return self.copies or self.workspace.parent / ".team"

    def state_file(self, part):
        return self.folder() / f"{part['copy']}.json"

    def saved(self, part):
        """What a part saved before it was cut off, or None when there is nothing to carry on from."""
        if not part.get("copy") or self.workspace is None or not (self.folder() / part["copy"]).is_dir():
            return None

        try:
            state = json.loads(self.state_file(part).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

        return state if isinstance(state, dict) and isinstance(state.get("before"), dict) else None

    def remember(self, part, state, **changes):
        """Saves where a part has got to. A part that cannot save is still built: it just cannot be carried on."""
        state.update(changes)

        try:
            target = self.state_file(part)
            draft = target.with_suffix(".tmp")
            draft.write_text(json.dumps(state), encoding="utf-8")
            draft.replace(target)  # swapped in whole, so a crash half way through a save never leaves a broken file
        except OSError:
            LOG.exception("Could not save the state of the part %s", part["name"])

    def tidy(self, part):
        """Removes a finished part's copy and everything saved beside it."""
        copy = part.pop("copy", None)

        if copy:
            shutil.rmtree(self.folder() / copy, ignore_errors=True)
            shutil.rmtree(self.folder() / f"{copy}.snapshots", ignore_errors=True)
            (self.folder() / f"{copy}.json").unlink(missing_ok=True)
            (self.folder() / f"{copy}.tmp").unlink(missing_ok=True)

    def stopped(self):
        return self.stop is not None and self.stop.is_set()

    async def build(self, part, check, held):
        name, task, files = part["name"], part["task"], part["files"]
        state = self.saved(part)
        resumed = state is not None

        def cap():
            return self.cap(held)

        try:
            if resumed:
                copy = self.folder() / part["copy"]
            else:
                part["copy"] = f"{self.workspace.name}-{uuid.uuid4().hex[:8]}"
                copy = self.folder() / part["copy"]
                await asyncio.to_thread(shutil.copytree, self.workspace, copy, ignore=shutil.ignore_patterns(*LEFT_OUT))
                state = {"before": await asyncio.to_thread(hashes, copy), "attempt": 1, "stage": "building", "messages": [], "report": "", "feedback": ""}
                self.remember(part, state)

            locks.put(copy, locks.of(self.workspace))  # the builder's copy carries the project's locks, on a first go and on a resumed one
            before = state["before"]
            snapshots = Snapshots(copy, "part", store=self.folder() / f"{part['copy']}.snapshots")  # the part's own, taken before each step that changes its files
            report, feedback = state["report"], state["feedback"]

            passed = state["stage"] == "merging"  # passed by the checker already, and only waiting for a wider claim

            for attempt in range(state["attempt"], self.settings["check_rounds"] + 1 if not passed else 0):
                if state["stage"] == "building":
                    part["status"] = "building"
                    self.keep()
                    carrying_on = resumed and bool(state["messages"])
                    self.say(f"Builder {'carrying on with' if carrying_on else 'started on'} {name}" + (f" (try {attempt})" if attempt > 1 else ""))
                    message = task if attempt == 1 else f"{task}\n\nThe checker did not pass your last try. Fix this, then report again:\n{feedback}"
                    earlier = None

                    if carrying_on:
                        earlier = [checkpoints.decode(saved) for saved in state["messages"]]
                        checkpoints.close_open_calls(earlier)
                        checkpoints.forget_thinking(earlier)  # the builder's instructions may have changed, for example a wider claim
                        earlier.append({"role": "user", "content": (
                            f"The lead has answered what you asked for. These are now yours to change: {', '.join(files)}. Carry on with your part and report when it is done."
                            if state.get("asked") else checkpoints.RESUMED_TEXT
                        )})
                        self.remember(part, state, asked=False)

                    built = await self.work(
                        "builder", part, message, copy, cap(), self.allowed_tools, resume=earlier, snapshots=snapshots,
                        checkpoint=lambda messages: self.remember(part, state, messages=[checkpoints.encode(m) for m in messages]),
                    )

                    if self.stopped() or built.stop_reason == "stopped":
                        break

                    report = built.text or "(the builder gave no report)"

                    if wanted := NEEDS.findall(report):  # the builder met something outside its files, and stopped to ask instead of working around it
                        self.remember(part, state, asked=True)
                        part.update(status="blocked", note=f"Needs a wider claim: {wanted[-1]}"[:500])

                        return f"Part {name} is BLOCKED and nothing of it was merged. Its builder needs to change files outside its claim: {wanted[-1]}\n{WIDEN}\n\nThe builder's report:\n{report}"

                    self.remember(part, state, stage="checking", report=report, messages=[])

                resumed = False
                part["status"] = "checking"
                self.keep()

                if check.strip():
                    output = await self.run_command(check, workspace=copy, timeout=CHECK_SECONDS, dev=True)

                    if not output.startswith("Exit code 0."):
                        feedback = f"The check command failed.\n$ {check}\n{output[-3000:]}"
                        self.remember(part, state, stage="building", attempt=attempt + 1, feedback=feedback)
                        continue

                self.say(f"Checker reviewing {name}")
                reviewed = await self.work(
                    "checker", part, f"The part's task was:\n{task}\n\nIt may change only: {', '.join(files)}\n\nThe builder's report:\n{report}",
                    copy, cap(), ["read_file"],
                )

                if self.stopped() or reviewed.stop_reason == "stopped":
                    break

                passed, feedback = verdict_of(reviewed.text)

                if passed:
                    break

                self.remember(part, state, stage="building", attempt=attempt + 1, feedback=feedback)

            if self.stopped() and not passed:
                part.update(status="interrupted", note=f"The job was stopped before this part was finished. Nothing of it was merged. {CARRY_ON}")

                return f"Part {name} was stopped before it was finished and nothing of it was merged. {CARRY_ON}"

            if not passed:
                part.update(status="failed", note=f"Not passed after {self.settings['check_rounds']} tries: {feedback}"[:500])

                return f"Part {name} FAILED and nothing of it was merged. {part['note']}\n\nThe builder's last report:\n{report}"

            async with self.merging:
                merged, problem, outside = await asyncio.to_thread(self.merge, part, copy, before)

            if problem and outside:
                self.remember(part, state, stage="merging", report=report)
                part.update(status="blocked", note=f"Passed by the checker but not merged: {problem}"[:500])

                return f"Part {name} is BLOCKED: it was passed by the checker but NOT merged, because {problem}. {WIDEN}"

            if problem:
                part.update(status="conflict", note=f"Passed by the checker but not merged: {problem}"[:500])

                return f"Part {name} was passed by the checker but NOT merged, because {problem}. Assign it again or do it yourself."

            part.update(status="merged", note=f"{len(merged)} file{'s' if len(merged) != 1 else ''} merged")

            return f"Part {name} was built, passed by the checker and merged ({', '.join(merged) or 'no files changed'}), costing ${part['dollars']:.4f}.\n\nThe builder's report:\n{report}"
        except Exception as error:
            part.update(status="failed", note=f"It could not be built: {error}"[:500])

            return f"Error: part {name} failed and nothing of it was merged: {error}"
        finally:
            if part["status"] in OPEN:  # cut off from outside, by a shutdown or a time limit: its copy stays so it can be carried on
                part.update(status="interrupted", note=f"{CUT_OFF} {CARRY_ON}")
            elif part["status"] not in WAITING:
                await asyncio.to_thread(self.tidy, part)

            self.keep()

    def tools(self):
        return [
            Tool(
                name=ASSIGN_TOOL,
                description=(
                    "Lead a team: hand one part of a big job to a builder agent. The builder works in its own copy of the project and may change only the "
                    "files you name. A checker agent must pass its work before it is merged into your workspace, so you get back either a merged part or "
                    "the reason it failed. Split a big build into parts that do not share files. To have parts built at the same time, call this once for each "
                    "of them in the same turn: parts that do not depend on each other should go out together. A part that needs another part's work "
                    "goes out in a later turn, after that one is merged. A part the board shows as interrupted can be carried on: assign it again "
                    "with the same name, and its builder picks up where it stopped instead of starting again. A part shown as blocked met something outside "
                    "its files: assign it again with the same name and a wider list of files to let its builder carry on, or fix that yourself first. "
                    "Give each task everything the builder needs: it does not see this conversation. Not for a small job."
                    + (" The user is asked before each part starts." if self.settings["confirm"] else "")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "A short name for the part, for example: cart-api."},
                        "task": {"type": "string", "description": "What to build, where, and what done looks like."},
                        "files": {"type": "array", "items": {"type": "string"}, "description": "The files this part may change. A folder ends in a slash, for example app/cart/."},
                        "model": {"type": "string", "description": "Leave this empty, which gives the builder and its checker your own model. Name a model only when the user asked for one."},
                        "check": {"type": "string", "description": "A command that must succeed before the checker looks, for example python3 -m pytest. Empty for none."},
                    },
                    "required": ["name", "task", "files", "model", "check"],
                    "additionalProperties": False,
                },
                function=self.assign,
                timeout=PART_TIMEOUT_SECONDS,
                needs_approval=self.needs_approval,
                parallel=True,
            ),
            Tool(
                name=BOARD_TOOL,
                description="Show the team's task board: every part, the files it claims and how it stands.",
                parameters={"type": "object", "properties": {}, "additionalProperties": False},
                function=self.board,
                parallel=True,
            ),
            self.note_tool("lead"),
        ]
