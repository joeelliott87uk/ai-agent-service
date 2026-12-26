"""Outside coding tools in the Code window: Claude Code, Codex, and any other the owner adds. Each is a program the
owner already has and is signed in to, run in a terminal in the project, so the work is done on their own plan with it.

What this app adds is everything around the tool. A sitting is a job, so what it changed is saved and waits in Changes
to be reviewed, accepted or put back, the same as an agent's. The tool is handed this app's own tool server for the
sitting, which gives it the project's rules, a way to stop and ask the owner, plans the owner approves phase by phase,
comments on the owner's code and the project's tests. And the owner's locks hold: a tool that can be told to ask before
each change is refused a locked file before it touches it, and for every tool the folder is watched, so a locked file
that was changed anyway is put back and the owner is told.

Nothing here knows one tool from another beyond the few lines that say how each is started."""
import asyncio
import json
import logging
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import Project, Setting, ToolSession, now
from app.runtime import changes, checks, code_notes, folders, locks, terminals, workflows
from app.runtime.approvals import approvals, reason_of
from app.runtime.snapshots import END_OF_JOB

LOG = logging.getLogger("uvicorn.error")

SERVER_NAME = "code_window"  # what this app's tool server is called inside the tool
WATCH_SECONDS = 3  # how often a sitting's folder is looked at for changes
MOST_STEPS = 500
MOST_FLAGS = 50
EXTRA = "CODING_TOOLS"  # more tools, set by the owner: "Name=command with {mcp_url} in it; Other=command"
HOOK = Path(__file__).parent / "outside_hook" / "before.py"  # in a folder of its own: run as a script, it must not find this folder's files in place of Python's own
PATH_KEYS = ("file_path", "path", "notebook_path")  # how a tool names the file a step is about to change

# How each known tool is started. program is what is looked for on this computer. words are what it is started with,
# where {mcp_url} is this app's tool server for the sitting, {mcp_file} a file that names it the way Claude Code reads,
# and {hooks_file} a settings file that has the tool ask before each change. Only what a line uses is made.
# install is the one command that puts it on this computer, run for the owner in a terminal when they ask.
# own_keys are the settings a tool reads a paid key from. They are held back from it: this app keeps its own keys for
# the models in those settings, and a tool that found one would bill the owner for each request in place of using the
# plan they are signed in to it with.
KNOWN = [
    {
        "id": "claude", "title": "Claude Code", "program": "claude", "words": ["--mcp-config", "{mcp_file}", "--settings", "{hooks_file}"], "asks_first": True,
        "install": "npm install -g @anthropic-ai/claude-code", "sign_in": ["auth", "login"], "own_keys": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"),
        # Run without its screen, as the model behind an agent: its own tools off, this app's tool server the only one,
        # every tool of that server allowed, and the agent's instructions in place of its own. It prints a line of JSON for
        # each thing it does, and its last words come in the last of them under "result". A tool call waits as long as
        # the owner takes to answer an approval.
        "headless": {
            "words": ["-p", "--output-format", "stream-json", "--verbose", "--tools", "", "--strict-mcp-config", "--mcp-config", "{mcp_file}", "--allowedTools", "mcp__" + SERVER_NAME, "--system-prompt-file", "{system_file}"],
            "answer": "json:result", "settings": {"MCP_TOOL_TIMEOUT": "86400000", "MCP_TIMEOUT": "60000", "MCP_CONNECTION_NONBLOCKING": "false", "ENABLE_TOOL_SEARCH": "false"},
            # It prints a line as it starts, saying how it got on with each tool server. When it says it could not
            # reach this app's, it is stopped there and started again, before it answers as though it had no tools
            "ready": {"line": {"type": "system", "subtype": "init"}, "servers": "mcp_servers", "state": "status", "is": "connected", "never": "failed"},
            # It can hold tools back to be looked up when wanted, and the tool that looks them up is one of its own, which
            # are off here: a tool held back can then never be used. ENABLE_TOOL_SEARCH above tells it to hold none back.
            # Should it still answer a call by saying there is no such tool, it prints that in a line like this one, and
            # a turn in which no call got through is started again
            "lost": {"line": {"type": "user"}, "says": "No such tool available"},
            # How it is given the pictures in a conversation: its message is sent as a line of JSON with them in it,
            # which it takes when told so with these words
            "pictures": {"as": "message", "words": ["--input-format", "stream-json"]},
            "model_words": ["--model", "{model}"],  # how it is told which of its maker's models to use
        },
    },
    {
        "id": "codex", "title": "Codex", "program": "codex", "words": ["-c", 'mcp_servers.' + SERVER_NAME + '.url="{mcp_url}"'], "asks_first": False,
        "install": "npm install -g @openai/codex", "sign_in": ["login"], "own_keys": ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORG_ID", "CODEX_API_KEY"),
        # Run without its screen: it may read and may not write, so every change goes through this app's tools. It has
        # no place for instructions of its own, so they go at the top of what it is asked. Its last words go to a file.
        "headless": {
            "words": ["exec", "--skip-git-repo-check", "--sandbox", "read-only", "--ephemeral", "--color", "never", "-o", "{answer_file}", "-c", 'mcp_servers.' + SERVER_NAME + '.url="{mcp_url}"', "-c", "mcp_servers." + SERVER_NAME + ".tool_timeout_sec=86400", "-"],
            "answer": "file", "system_in_prompt": True, "model_words": ["-m", "{model}"],
            "pictures": {"as": "files", "words": ["-i", "{picture}"], "after": 1},  # each as a file, named straight after its first word
        },
    },
]
PAID_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY")  # held back from a tool the owner added, for the same reason
SETTING = "coding_tools"  # where the owner's own choices are kept: where a tool is, when it was not found, and tools they added
MOST_ADDED = 12

live = {}  # session id -> Sitting, for the sittings running in this server
by_token = {}  # token -> Sitting
guard = threading.Lock()


class Refused(ValueError):
    pass


def extra():
    """Tools the owner added by a setting, each a whole command line."""
    found = []

    for part in os.environ.get(EXTRA, "").split(";"):
        name, _, command = part.partition("=")

        if name.strip() and command.strip():
            found.append({"id": name.strip().lower().replace(" ", "-")[:80], "title": name.strip()[:200], "line": command.strip(), "asks_first": False})

    return found


def first_word(line):
    """The program a command line starts, whether or not it is in quotes."""
    line = line.strip()

    return line[1:].split('"')[0] if line.startswith('"') else line.split()[0]


def filled(text, made):
    """A word or a line with each {name} it uses put in. Any other braces are left as they are."""
    for name, value in made.items():
        text = text.replace("{" + name + "}", value)

    return text


def places():
    """Folders a tool is often installed to that a server started from a shortcut or a script may not have on its path."""
    home = Path.home()
    found = [home / ".local" / "bin", home / ".claude" / "local", home / ".npm-global" / "bin", home / "AppData" / "Roaming" / "npm", home / "AppData" / "Local" / "Programs" / "claude"]

    if os.environ.get("APPDATA"):
        found.append(Path(os.environ["APPDATA"]) / "npm")

    return os.pathsep.join(str(place) for place in found)


def where(program, said=None):
    """Where a program is: where the owner said, else on the path, else in one of the usual places."""
    if said:
        return said if Path(said).is_file() else shutil.which(said)

    return shutil.which(program) or shutil.which(program, path=places())


def chosen(session, owner_id):
    """The owner's own choices: {"paths": {tool id: where it is}, "added": [{"title", "line"}], "models": {tool id:
    [the models of its maker's the owner wants to choose between, by the names the tool itself takes]}}."""
    if session is None:
        return {"paths": {}, "added": [], "models": {}}

    owned = Setting.owner_id.is_(None) if owner_id is None else Setting.owner_id == owner_id
    saved = session.scalar(select(Setting).where(owned, Setting.name == SETTING))
    value = saved.value if saved and isinstance(saved.value, dict) else {}

    return {"paths": dict(value.get("paths") or {}), "added": list(value.get("added") or []), "models": {key: list(names) for key, names in (value.get("models") or {}).items()}}


def choose(session, owner_id, paths, added, models=None):
    """Saves the owner's choices, tidied. A path left empty is forgotten, so the tool is looked for again."""
    tidy_paths = {str(key)[:80]: str(value).strip().strip('"')[:1000] for key, value in (paths or {}).items() if str(value).strip()}
    tidy_added = [{"title": str(item.get("title") or "").strip()[:200], "line": str(item.get("line") or "").strip()[:2000]} for item in (added or []) if isinstance(item, dict)]
    tidy_added = [item for item in tidy_added if item["title"] and item["line"]][:MOST_ADDED]
    owned = Setting.owner_id.is_(None) if owner_id is None else Setting.owner_id == owner_id
    saved = session.scalar(select(Setting).where(owned, Setting.name == SETTING))

    if saved is None:
        saved = Setting(owner_id=owner_id, name=SETTING, value={})
        session.add(saved)

    kept = chosen(session, owner_id)["models"] if models is None else models
    tidy_models = {str(key)[:80]: list(dict.fromkeys(str(name).strip()[:100] for name in names if str(name).strip()))[:12] for key, names in kept.items()}
    saved.value = {"paths": tidy_paths, "added": tidy_added, "models": {key: names for key, names in tidy_models.items() if names}}
    saved.updated_at = now()
    session.commit()

    return chosen(session, owner_id)


def tools(session=None, owner_id=None):
    """Every tool that could be run, with where it is on this computer when it is."""
    mine = chosen(session, owner_id)
    added = [{"id": "own-" + item["title"].lower().replace(" ", "-")[:70], "title": item["title"], "line": item["line"], "asks_first": False, "own": True} for item in mine["added"]]
    listed = []

    for tool in KNOWN + extra() + added:
        said = mine["paths"].get(tool["id"])
        listed.append({**tool, "found": where(tool.get("program") or first_word(tool["line"]), said if tool.get("program") else None), "said": said or "", "models": mine["models"].get(tool["id"], [])})

    return listed


BASE = {"address": ""}  # where this server itself listens, noted from the requests that reach it


def own_base():
    return BASE["address"] or f"http://127.0.0.1:{os.environ.get('PORT') or 8000}"


def tools_for_everyone():
    """Every tool with where it is, read with the choices saved for the app, for a caller that has no request to go by."""
    from app.persistence.database import SessionLocal

    try:
        with SessionLocal() as session:
            return tools(session, None)
    except Exception:
        return tools()


def shown_tools(session=None, owner_id=None):
    return [
        {
            "id": tool["id"], "title": tool["title"], "installed": bool(tool["found"]), "asks_first": tool["asks_first"],
            "where": tool["found"] or "", "said": tool["said"], "install": tool.get("install") or "", "own": bool(tool.get("own")),
            "can_sign_in": bool(tool["found"] and tool.get("sign_in")), "as_agent": bool(tool["found"] and tool.get("headless")),
            "models": tool["models"], "takes_models": bool((tool.get("headless") or {}).get("model_words")),
        }
        for tool in tools(session, owner_id)
    ]


def sign_in(session, project, tool_id, owner_id=None, cols=80, rows=24):
    """Runs a tool's own sign-in in a terminal, where it opens the owner's browser or gives them a link. This app's paid
    keys are held back from it, so it signs in to the owner's plan and not to a key."""
    tool = next((item for item in tools(session, owner_id) if item["id"] == tool_id), None)

    if tool is None or not tool["found"] or not tool.get("sign_in"):
        raise Refused("That tool has no sign-in that can be started from here. Run it, and sign in where it asks.")

    try:
        return terminals.start(project, cols=cols, rows=rows, run=joined([tool["found"], *tool["sign_in"]]), name=f"Sign in to {tool['title']}", without=tool.get("own_keys") or PAID_KEYS)
    except terminals.Refused as error:
        raise Refused(str(error))


def install(session, project, tool_id, owner_id=None, cols=80, rows=24):
    """Runs a tool's own install command in a terminal in the project, where the owner can watch it."""
    tool = next((item for item in tools(session, owner_id) if item["id"] == tool_id), None)

    if tool is None or not tool.get("install"):
        raise Refused("There is no install command for that tool. Install it the way its maker says, then say where it is.")

    try:
        return terminals.start(project, cols=cols, rows=rows, run=tool["install"], name=f"Install {tool['title']}")
    except terminals.Refused as error:
        raise Refused(str(error))


def joined(words):
    return subprocess.list2cmdline(words) if terminals.WINDOWS else shlex.join(words)


def command_for(tool, mcp_url, hook_url, folder):
    """The command line that starts a tool for one sitting, and writes the small files it is pointed at into `folder`."""
    made = {"mcp_url": mcp_url}

    def path_of(name, content):
        target = Path(folder) / name
        target.write_text(json.dumps(content), encoding="utf-8")

        return str(target)

    line = tool.get("line")
    used = line if line is not None else " ".join(tool["words"])

    if "{mcp_file}" in used:
        made["mcp_file"] = path_of("mcp.json", {"mcpServers": {SERVER_NAME: {"type": "http", "url": mcp_url}}})

    if "{hooks_file}" in used:
        ask = joined([sys.executable, "-I", str(HOOK), hook_url])
        made["hooks_file"] = path_of("settings.json", {"hooks": {"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [{"type": "command", "command": ask, "timeout": 30}]}]}})

    if line is not None:
        return filled(line, made)

    return joined([tool["found"], *[filled(word, made) for word in tool["words"]]])


class Sitting:
    """One tool running in one project, while this server is up."""

    def __init__(self, engine, row, project, tool, terminal, token, folder, before):
        self.engine = engine
        self.id = row.id
        self.project_id = project.id
        self.workspace = project.path
        self.tool = tool
        self.terminal = terminal
        self.token = token
        self.folder = folder  # where its small files are, removed when it ends
        self.snapshots = before  # the folder's saved states, the first of them taken before the tool was started
        self.last = before.tree()  # the folder as it was last seen
        self.ending = False

    def changed(self, session, key, add, most):
        row = session.get(ToolSession, self.id)

        if row is not None:
            setattr(row, key, ([*(getattr(row, key) or []), add])[-most:])
            row.updated_at = now()
            session.commit()

    def note(self, key, add, most):
        try:
            with Session(self.engine) as session:
                self.changed(session, key, add, most)
        except Exception:
            LOG.exception("Could not note what an outside tool did")

    def look(self):
        """Saves the folder when it has changed since it was last seen, after putting back anything locked that was changed."""
        present = self.snapshots.tree()

        if not present or present == self.last:
            return

        if self.last is not None:
            moved = self.snapshots.between(self.last, present)
            held = sorted(path for path in moved if locks.covering(self.workspace, path))

            if held:
                numbers = self.snapshots.numbers()

                if numbers:
                    self.snapshots.revert(numbers[-1]["number"], only=held, locked_too=True)

                for path in held:
                    self.note("flags", {"path": path, "what": "put back", "at": now().isoformat()}, MOST_FLAGS)

                present = self.snapshots.tree() or present
                moved = {path: sides for path, sides in moved.items() if path not in held}

            if moved:
                self.snapshots.take(f"{self.tool['title']} changed {len(moved)} file{'' if len(moved) == 1 else 's'}")

        self.last = present

    def watch(self):
        while not self.terminal.ended:
            time.sleep(WATCH_SECONDS)

            try:
                self.look()
            except Exception:
                LOG.exception("Could not look at what an outside tool changed")

        end(self)


def end(sitting):
    """Closes a sitting: the folder is saved one last time as where its job ended."""
    with guard:
        if sitting.ending or sitting.id not in live:
            return

        sitting.ending = True
        by_token.pop(sitting.token, None)  # the tool's word stops working first

    try:
        sitting.look()
        sitting.snapshots.take(END_OF_JOB)
    except Exception:
        LOG.exception("Could not save where an outside tool stopped")

    approvals.deny_agent(sitting.id)
    shutil.rmtree(sitting.folder, ignore_errors=True)

    try:
        with Session(sitting.engine) as session:
            row = session.get(ToolSession, sitting.id)

            if row is not None:
                row.status = "finished"
                row.updated_at = now()
                session.commit()
    except Exception:
        LOG.exception("Could not close an outside tool's job")

    with guard:
        live.pop(sitting.id, None)  # last, so nothing sees a job that is neither running nor closed


def start(session, project, tool_id, base, cols=80, rows=24, owner_id=None):
    """Starts a tool in the project, in a terminal of its own. base is this server's own address, which the tool is
    given to reach the tool server and to ask before a change."""
    tool = next((item for item in tools(session, owner_id) if item["id"] == tool_id), None)

    if tool is None:
        raise Refused("That tool is not known here.")

    if not tool["found"]:
        raise Refused(f"{tool['title']} was not found on this computer. Open Set up tools to install it, or to say where it is.")

    token = secrets.token_urlsafe(32)
    folder = tempfile.mkdtemp(prefix="code-window-")
    row = ToolSession(project_id=project.id, folder=project.path, tool=tool["id"], title=tool["title"], status="running")
    session.add(row)
    session.commit()

    before = folders.snapshots_for(changes.OUTSIDE, project.path, row.id)
    before.take(f"Before {tool['title']} started")  # first, so nothing the tool does is taken for how things were

    try:
        line = command_for(tool, f"{base}/outside/{token}/mcp", f"{base}/outside/{token}/before", folder)
        terminal = terminals.start(project, cols=cols, rows=rows, run=line, name=tool["title"], without=tool.get("own_keys") or PAID_KEYS)
    except (terminals.Refused, OSError, KeyError, ValueError) as error:
        row.status = "finished"
        row.deleted_at = now()
        session.commit()
        shutil.rmtree(folder, ignore_errors=True)
        raise Refused(str(error))

    sitting = Sitting(session.get_bind(), row, project, tool, terminal, token, folder, before)

    with guard:
        live[row.id] = sitting
        by_token[token] = sitting

    threading.Thread(target=sitting.watch, daemon=True, name=f"outside-{row.id}").start()

    return row, terminal


def settle(session, project):
    """A sitting that says it is running and is not, because the server stopped under it, is closed where the folder stands."""
    rows = session.scalars(select(ToolSession).where(ToolSession.project_id == project.id, ToolSession.status == "running")).all()

    for row in rows:
        if row.id not in live:
            try:
                folders.snapshots_for(changes.OUTSIDE, row.folder, row.id).take(END_OF_JOB)
            except Exception:
                LOG.exception("Could not close an outside tool's job")

            row.status = "finished"
            row.updated_at = now()

    session.commit()


def listing(session, project):
    """The sittings running in the project, each with what it is waiting for the owner to answer."""
    settle(session, project)
    running = [sitting for sitting in list(live.values()) if sitting.project_id == project.id]
    listed = []

    for sitting in running:
        row = session.get(ToolSession, sitting.id)
        listed.append({
            "id": str(sitting.id), "tool": sitting.tool["id"], "title": sitting.tool["title"], "terminal": sitting.terminal.id,
            "asks_first": sitting.tool["asks_first"], "approvals": approvals.pending(sitting.id),
            "plan": row.plan if row else None, "flags": (row.flags or []) if row else [],
        })

    return listed


def asked_by(session_id):
    """The sitting that is asking, when the id on a question is a sitting's and not an agent's."""
    return live.get(session_id)


# ---- before a change, for a tool that asks first ----

def before(sitting, step):
    """Whether a step may go ahead, and the reason when it may not. The step is noted either way."""
    given = step.get("tool_input") if isinstance(step.get("tool_input"), dict) else {}
    name = str(step.get("tool_name") or "a step")[:80]
    paths = [str(given[key]) for key in PATH_KEYS if isinstance(given.get(key), str) and given[key]]
    shown = {key: (value if len(value) <= 4000 else value[:4000] + "…") for key, value in given.items() if isinstance(value, str)}
    reason = ""

    for path in paths:
        target = Path(path) if Path(path).is_absolute() else Path(sitting.workspace) / path

        try:
            inside = target.resolve().is_relative_to(Path(sitting.workspace).resolve())
        except OSError:
            inside = False

        if not inside:
            continue  # outside the project is the tool's own business, and its own permissions decide

        try:
            locks.check(sitting.workspace, str(target))
        except locks.Locked as error:
            reason = str(error)
            sitting.note("flags", {"path": locks.relative(sitting.workspace, str(target)), "what": "refused", "at": now().isoformat()}, MOST_FLAGS)
            break

    sitting.note("steps", {"tool": name, "arguments": shown, "refused": reason, "at": now().isoformat()}, MOST_STEPS)

    return {"allow": not reason, "reason": reason}


# ---- this app's tool server, as a sitting reaches it ----

def rules(sitting):
    held = locks.of(sitting.workspace)
    locked = "These paths are locked by the owner and must not be changed, moved or deleted: " + ", ".join(sorted(held)) + "." if held else "Nothing in this project is locked."

    return (
        f"You are working in the owner's Code window, in the project at {sitting.workspace}. {locked} "
        "Every file you change is saved and shown to the owner to review, and they can put any of it back. "
        "For a job of more than a few steps, call propose_plan first and wait for the owner's answer; when a phase the owner wanted to review is done, call complete_phase and wait. "
        "Before anything that cannot be undone or that reaches outside this project, call ask_owner. "
        "To say something about a line of the owner's code without changing it, call comment_on_code."
    )


def schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required)}


TEXT = {"type": "string"}
OFFERED = [
    {"name": "project_rules", "description": "The owner's rules for this project: what is locked and how your work is reviewed. Read these before you start.", "inputSchema": schema({})},
    {"name": "ask_owner", "description": "Stop and ask the owner to approve something before you do it. Waits for their answer. Use it before anything that cannot be undone, deletes work, spends money or reaches outside the project.", "inputSchema": schema({"what": TEXT, "why": TEXT}, ["what"])},
    {
        "name": "propose_plan",
        "description": "Propose a plan for the job as named phases, and wait for the owner to approve it. They may change phases before they approve, and what comes back is the plan as approved. Mark a phase review: true to stop for the owner when it is done.",
        "inputSchema": schema({"name": TEXT, "phases": {"type": "array", "items": schema({"name": TEXT, "instructions": TEXT, "review": {"type": "boolean"}}, ["name", "instructions"])}}, ["name", "phases"]),
    },
    {"name": "complete_phase", "description": "Say the current phase of the approved plan is done. When the owner wanted to review that phase, this waits for them to approve it, and a no comes back with what they want changed.", "inputSchema": schema({"summary": TEXT}, ["summary"])},
    {"name": "comment_on_code", "description": "Leave a comment on a line of a file in the project, for the owner to read beside their code. Changes nothing.", "inputSchema": schema({"path": TEXT, "line": {"type": "integer"}, "end_line": {"type": "integer"}, "comment": TEXT}, ["path", "line", "comment"])},
    {"name": "run_project_tests", "description": "Run the project's own tests and get back how they went. The owner is asked first.", "inputSchema": schema({})},
]


def refusal(answer, otherwise):
    why = reason_of(answer)

    return f"The owner said no. Their reason: {why}" if why else otherwise


def save_plan(sitting, plan):
    with Session(sitting.engine) as session:
        row = session.get(ToolSession, sitting.id)
        row.plan = plan
        row.updated_at = now()
        session.commit()


def plan_of(sitting):
    with Session(sitting.engine) as session:
        row = session.get(ToolSession, sitting.id)

        return dict(row.plan) if row and row.plan else None


async def call(sitting, name, given):
    """Runs one of this app's tools for a sitting and returns what the tool is told."""
    ask = lambda tool, arguments: approvals.ask(sitting.id, tool, arguments, worker=sitting.tool["title"])

    if name == "project_rules":
        return rules(sitting)

    if name == "ask_owner":
        answer = await ask("ask_owner", {"what": str(given.get("what") or "")[:2000], "why": str(given.get("why") or "")[:2000]})

        return "The owner approved. Go ahead." if answer else refusal(answer, "The owner said no. Do not do it.")

    if name == "propose_plan":
        phases = [{"name": phase.get("name"), "instructions": phase.get("instructions"), "gate": "approval" if phase.get("review") else "none"} for phase in given.get("phases") or [] if isinstance(phase, dict)]
        proposal = {"name": str(given.get("name") or ""), "scope": "This sitting", "phases": phases}
        _, problem = workflows.checked(proposal["name"], proposal["scope"], phases)

        if problem:
            return f"That plan cannot be used: {problem}."

        answer = await ask("propose_workflow", proposal)  # the owner's changes are made to the proposal itself as they approve it

        if not answer:
            return refusal(answer, "The owner did not approve the plan. Ask them what they want instead.")

        plan, problem = workflows.checked(proposal["name"], proposal["scope"], proposal["phases"])

        if problem:
            return f"The plan as the owner changed it cannot be used: {problem}."

        kept = {"name": plan["name"], "phases": [{"name": phase["name"], "instructions": phase["instructions"], "review": phase.get("gate") == "approval"} for phase in plan["phases"]], "phase": 0}
        save_plan(sitting, kept)

        return "The owner approved this plan. Follow it phase by phase, and call complete_phase at the end of each:\n" + json.dumps(kept["phases"], indent=1)

    if name == "complete_phase":
        plan = plan_of(sitting)

        if not plan or plan["phase"] >= len(plan["phases"]):
            return "There is no phase to complete. Propose a plan first."

        phase = plan["phases"][plan["phase"]]

        if phase.get("review"):
            answer = await ask("complete_phase", {"phase": phase["name"], "summary": str(given.get("summary") or "")[:4000]})

            if not answer:
                return refusal(answer, "The owner did not approve this phase. Ask them what they want changed, then call complete_phase again.")

        plan["phase"] += 1
        save_plan(sitting, plan)
        left = plan["phases"][plan["phase"]:]

        return f"Phase done. Next: {left[0]['name']}. {left[0]['instructions']}" if left else "That was the last phase. The plan is finished."

    if name == "comment_on_code":
        with Session(sitting.engine) as session:
            project = session.get(Project, sitting.project_id)

            try:
                _, problem = code_notes.add(session, project, str(given.get("path") or ""), given.get("line"), given.get("end_line"), str(given.get("comment") or ""), sitting.tool["title"])
            except (ValueError, TypeError):
                problem = "line must be a number."

        return f"Error: {problem}" if problem else "The comment is beside the owner's code."

    if name == "run_project_tests":
        if not await ask("run_project_tests", {}):
            return "The owner did not want the tests run now."

        with Session(sitting.engine) as session:
            project = session.get(Project, sitting.project_id)
            session.expunge(project)

        return await asyncio.to_thread(checks.run_and_wait, project)

    raise LookupError(name)


async def answer(sitting, message):
    """One message of the tool-server protocol, answered. None for a message that wants no answer."""
    method, number = message.get("method"), message.get("id")

    def reply(result=None, error=None):
        return {"jsonrpc": "2.0", "id": number, **({"error": error} if error else {"result": result})}

    if number is None:
        return None  # a notice, such as that the tool has finished starting

    if method == "initialize":
        wanted = (message.get("params") or {}).get("protocolVersion") or "2025-06-18"

        return reply({"protocolVersion": wanted, "capabilities": {"tools": {}}, "serverInfo": {"name": SERVER_NAME, "version": "1"}, "instructions": rules(sitting)})

    if method == "ping":
        return reply({})

    if method == "tools/list":
        return reply({"tools": OFFERED})

    if method == "tools/call":
        params = message.get("params") or {}

        try:
            text = await call(sitting, params.get("name"), params.get("arguments") if isinstance(params.get("arguments"), dict) else {})
        except LookupError:
            return reply(error={"code": -32602, "message": "There is no such tool here."})
        except Exception as error:
            LOG.exception("One of the Code window's tools failed for an outside tool")
            return reply({"content": [{"type": "text", "text": f"Error: {error}"}], "isError": True})

        return reply({"content": [{"type": "text", "text": str(text)}], "isError": str(text).startswith("Error:")})

    return reply(error={"code": -32601, "message": "Not something this server does."})
