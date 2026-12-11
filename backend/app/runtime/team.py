"""A team on one job. The agent the user is talking to is the lead: it splits the job into parts and hands each one to a
builder. A builder works in its own copy of the project, so nothing it does can touch the real workspace or another
part. When it reports back, an optional check command is run and a checker agent reviews the work. Only a part the
checker passes is merged into the real workspace, and only the files that part claimed: a file is claimed by one part
at a time, and a file somebody else changed in the meantime is never overwritten. The task board says how every part
stands, and is saved with the run. Parts are built one at a time for now."""
import asyncio
import hashlib
import re
import shutil
import uuid
from pathlib import Path

from app.providers import registry
from app.runtime import pricing
from app.runtime.pricing import Budget
from app.runtime.swarm import inherited
from app.runtime.types import Tool
from app.tools import sandbox_tools

ASSIGN_TOOL = "assign_part"
BOARD_TOOL = "team_board"
LEFT_OUT = {".git", "node_modules", ".venv", "venv", "__pycache__", ".cache", ".pytest_cache", "dist", "build", ".next"}
VERDICT = re.compile(r"VERDICT:\s*(PASS|FAIL)\b[:\s]*(.*)", re.IGNORECASE)
CHECK_SECONDS = 600
PART_TIMEOUT_SECONDS = 2 * 60 * 60
OPEN = ("building", "checking")  # a part in one of these states still holds its files


def sweep(agents_folder):
    """Removes builders' copies left behind by a run that was cut off before it could tidy up. Called when the server
    starts, when no team can be at work. Returns how many were removed."""
    left = Path(agents_folder) / ".team"
    copies = [path for path in left.iterdir() if path.is_dir()] if left.is_dir() else []

    for copy in copies:
        shutil.rmtree(copy, ignore_errors=True)

    return len(copies)


def hashes(folder):
    """Every file under a folder with a fingerprint of what is in it, leaving out the folders that are only ever built."""
    found = {}

    for path in sorted(Path(folder).rglob("*")):
        relative = path.relative_to(folder)

        if path.is_file() and not LEFT_OUT.intersection(relative.parts):
            found[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()

    return found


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
        progress=None, stop=None, get_provider=None, board=None, save=None, run_command=sandbox_tools.run_command,
    ):
        self.settings = settings
        self.run_agent = run_agent
        self.lead_name = lead_name
        self.model_id = model_id
        self.allowed_tools = allowed_tools
        self.workspace = Path(workspace) if workspace is not None else None
        self.trusted = trusted
        self.budget = budget
        self.workflow = workflow
        self.approve = approve
        self.progress = progress
        self.stop = stop
        self.get_provider = get_provider or registry.get_provider
        self.parts = [dict(part) for part in board or []]
        self.save = save
        self.run_command = run_command

        for part in self.parts:  # a part that was being built when the run stopped was never merged, so it is free to be assigned again
            if part["status"] in OPEN:
                part.update(status="interrupted", note="The run stopped before this part was finished. Nothing of it was merged.")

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
        )

    def keep(self):
        if self.save is not None:
            self.save(self.state())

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
                f"Only these are yours to change: {', '.join(part['files'])}. A change to any other file will be thrown away, so do not make one.\n"
                "Do the whole of your part and check it yourself. Then reply with a short report: what you did, which files you changed, and anything unfinished."
            )
        else:
            text = (
                f"You are the checker on a team led by {self.lead_name}. A builder has finished the part called \"{part['name']}\", "
                "and it is merged into the project only if you pass it.\n"
                "Read what the builder changed and judge it against the task you are given. Do not change any file. Be strict: a part that does not do "
                "its task, or breaks something, fails.\n"
                "End your reply with exactly one of these lines:\nVERDICT: PASS\nVERDICT: FAIL: what must be fixed"
            )

        return text + inherited(self.workflow)

    async def work(self, role, part, message, workspace, cap, tools):
        """One agent of the team at work. What it spends is metered on its own and then put on the job's bill."""
        provider = await self.get_provider(part["model"])
        child = Budget(part["model"], cap)
        token = pricing.current_budget.set(child)

        try:
            return await self.run_agent(
                message, provider=provider, system=self.system(role, part), allowed_tools=tools, workspace=workspace, trusted=self.trusted,
                approve=self.approve, progress=self.progress, stop=self.stop, max_steps=self.settings["helper_steps"], budget=child,
            )
        finally:
            pricing.current_budget.reset(token)
            self.budget.add_extra("team", child.spent, child.estimated)
            part["dollars"] = round(part["dollars"] + child.spent, 6)

    def cap(self):
        cap = float(self.settings["helper_budget_dollars"])

        return cap if self.budget.limit is None else min(cap, self.budget.limit - self.budget.spent)

    def merge(self, part, copy, before):
        """Brings a passed part into the real workspace, or refuses the whole of it. Returns (merged files, why not)."""
        after = hashes(copy)
        changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
        outside = [path for path in changed if not claimed(path, part["files"])]

        if outside:
            return [], f"it changed files outside its claim ({', '.join(outside[:10])})"

        now = hashes(self.workspace)
        moved = [path for path in changed if now.get(path) != before.get(path)]

        if moved:
            return [], f"these files were changed by someone else while the part was being built ({', '.join(moved[:10])})"

        for path in changed:
            target = self.workspace / path

            if path in after:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(copy / path, target)
            else:
                target.unlink(missing_ok=True)

        return changed, None

    async def assign(self, name, task, files, model, check):
        name, files = name.strip(), [claim.strip().replace("\\", "/").lstrip("./") for claim in files if claim.strip()]

        if not name or not files:
            return "Error: a part needs a name and at least one file or folder that is its to change."

        if any(part["name"] == name and part["status"] in (*OPEN, "merged") for part in self.parts):
            return f"Error: there is already a part called {name}."

        if len([part for part in self.parts if part["status"] != "interrupted"]) >= self.settings["max_parts"]:
            return f"Error: this job has used its {self.settings['max_parts']} parts, which is the most allowed. Do the rest yourself."

        for other in self.parts:
            if other["status"] in OPEN and (taken := overlap(files, other["files"])):
                return f"Error: {', '.join(taken)} is claimed by the part {other['name']}, which is not finished. A file belongs to one part at a time."

        model_id = model.strip() or self.model_id

        try:
            await self.get_provider(model_id)
        except ValueError as error:
            return f"Error: {error}. Leave model empty to give the builder your own model."

        if self.cap() <= 0:
            return "Error: the job has no money left for another part."

        part = {"name": name, "task": task, "files": files, "model": model_id, "status": "building", "note": "", "dollars": 0.0}
        self.parts = [other for other in self.parts if other["name"] != name] + [part]
        self.keep()
        copy = self.workspace.parent / ".team" / f"{self.workspace.name}-{uuid.uuid4().hex[:8]}"

        try:
            await asyncio.to_thread(shutil.copytree, self.workspace, copy, ignore=shutil.ignore_patterns(*LEFT_OUT))
            before = await asyncio.to_thread(hashes, copy)
            report, feedback, passed = "", "", False

            for attempt in range(1, self.settings["check_rounds"] + 1):
                part["status"] = "building"
                self.keep()
                self.say(f"Builder started on {name}" + (f" (try {attempt})" if attempt > 1 else ""))
                message = task if attempt == 1 else f"{task}\n\nThe checker did not pass your last try. Fix this, then report again:\n{feedback}"
                built = await self.work("builder", part, message, copy, self.cap(), self.allowed_tools)
                report = built.text or "(the builder gave no report)"
                part["status"] = "checking"
                self.keep()

                if check.strip():
                    output = await self.run_command(check, workspace=copy, timeout=CHECK_SECONDS, dev=True)

                    if not output.startswith("Exit code 0."):
                        feedback = f"The check command failed.\n$ {check}\n{output[-3000:]}"
                        continue

                self.say(f"Checker reviewing {name}")
                reviewed = await self.work(
                    "checker", part, f"The part's task was:\n{task}\n\nIt may change only: {', '.join(files)}\n\nThe builder's report:\n{report}",
                    copy, self.cap(), ["read_file"],
                )
                passed, feedback = verdict_of(reviewed.text)

                if passed:
                    break

            if not passed:
                part.update(status="failed", note=f"Not passed after {self.settings['check_rounds']} tries: {feedback}"[:500])

                return f"Part {name} FAILED and nothing of it was merged. {part['note']}\n\nThe builder's last report:\n{report}"

            merged, problem = await asyncio.to_thread(self.merge, part, copy, before)

            if problem:
                part.update(status="conflict", note=f"Passed by the checker but not merged: {problem}"[:500])

                return f"Part {name} was passed by the checker but NOT merged, because {problem}. Assign it again or do it yourself."

            part.update(status="merged", note=f"{len(merged)} file{'s' if len(merged) != 1 else ''} merged")

            return f"Part {name} was built, passed by the checker and merged ({', '.join(merged) or 'no files changed'}), costing ${part['dollars']:.4f}.\n\nThe builder's report:\n{report}"
        except Exception as error:
            part.update(status="failed", note=f"It could not be built: {error}"[:500])

            return f"Error: part {name} failed and nothing of it was merged: {error}"
        finally:
            self.keep()
            await asyncio.to_thread(shutil.rmtree, copy, True)

    def tools(self):
        return [
            Tool(
                name=ASSIGN_TOOL,
                description=(
                    "Lead a team: hand one part of a big job to a builder agent. The builder works in its own copy of the project and may change only the "
                    "files you name. A checker agent must pass its work before it is merged into your workspace, so you get back either a merged part or "
                    "the reason it failed. Split a big build into parts that do not share files, and assign them one after another. "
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
            ),
            Tool(
                name=BOARD_TOOL,
                description="Show the team's task board: every part, the files it claims and how it stands.",
                parameters={"type": "object", "properties": {}, "additionalProperties": False},
                function=self.board,
            ),
        ]
