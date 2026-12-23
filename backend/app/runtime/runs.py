import asyncio
import logging
import re
import time

# uvicorn's own logger, so these lines show in the terminal the server runs in
LOG = logging.getLogger("uvicorn.error")

DETAIL_CHARS = 80
SAY_CHARS = 600
MAX_EVENTS = 200
LIVE_EVENTS = 30
DETAIL_KEYS = {
    "read_file": "path",
    "write_file": "path",
    "web_fetch": "url",
    "web_search": "query",
    "github_read": "repo",
    "github_issues": "repo",
    "open_pull_request": "title",
    "screenshot": "url",
    "run_command": "command",
    "edit_file": "path",
    "list_files": "path",
    "search_files": "pattern",
    "pull_request_from_workspace": "title",
    "download_repo": "repo", "start_server": "command", "screenshot_app": "path", "use_app": "path",
}
EXIT_CODE = re.compile(r"^Exit code (\d+)\.")


def shorten(text, limit):
    line = " ".join(text.split())

    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def detail_for(name, arguments):
    key = DETAIL_KEYS.get(name)
    value = (arguments or {}).get(key) if key and isinstance(arguments, dict) else None
    path = arguments.get("path") if isinstance(arguments, dict) else None

    if name == "github_read" and isinstance(value, str) and isinstance(path, str) and path.strip("/"):
        value = f"{value}/{path.strip('/')}"

    if not isinstance(value, str) or not value.strip():
        return None

    return shorten(value, DETAIL_CHARS)


def outcome_for(name, result):
    """Whether a finished tool call worked, and a few words on why not. None for a command that ran and ended with an
    exit code other than 0, which is not the same as failing to run."""
    text = result or ""

    if text.startswith("Error:"):
        if "did not approve" in text:
            return False, "declined"

        if "timed out" in text:
            return False, "timed out"

        return False, None

    if text.startswith("Stopped:"):
        return False, "stopped"

    if name == "run_command":
        code = EXIT_CODE.match(text)

        if code and code.group(1) != "0":
            return None, f"exit {code.group(1)}"  # it ran. What the code means is for whoever reads the output: a search that finds nothing ends this way too

    return True, None


FILE_LINES = (("Files made: ", "made"), ("Files changed: ", "changed"), ("Files removed: ", "removed"))


def files_in(result):
    """The lines at the end of a command's result that name the files it made, changed and removed."""
    found = {}

    for line in str(result or "").splitlines()[-3:]:
        for start, key in FILE_LINES:
            if line.startswith(start):
                found[key] = shorten(line[len(start):], 300)

    return found


def tool_item(name, detail, status, worker=None):
    return {"kind": "tool", "tool": name, "detail": detail, "status": status, "note": None, "seconds": None, **({"worker": worker} if worker else {})}


class Run:
    """What an agent is doing right now, what it has done so far, and whether the user has asked it to stop."""

    def __init__(self):
        self.started = time.monotonic()
        self.steps = 0
        self.tool = None
        self.detail = None
        self.stop = asyncio.Event()
        self.waiting = None  # why the run is waiting to try the model again, while it is
        self.asked = None  # when the model was last asked, so the page can say how long it has taken to answer
        self.turned = self.started  # when the run last moved from one thing to the next
        self.events = []
        self.open = []  # the calls running right now, each with when it started
        self.workflow = None  # the workflow this run follows, when it follows one
        self.team = None  # the team this run leads, when it leads one
        self.helpers = None  # the helpers this run may recruit, when it may
        self.inbox = []  # what the user has said to the agent while it works, until its next step takes it

    def add(self, item):
        self.events.append(item)
        del self.events[:-MAX_EVENTS]

    def record(self, event):
        kind = event["kind"]

        if kind == "look":  # a picture for the panel beside the chat, not a step of the run
            return

        worker = event.get("worker")  # set when a helper did this, not the agent the user is talking to

        if worker and kind not in ("say", "tool", "result"):  # a helper asking its model says nothing about what the lead is waiting for
            return

        if worker and kind == "say":
            text = shorten(event.get("text") or "", SAY_CHARS)

            if text:
                self.add({"kind": "say", "text": text, "worker": worker})

            return

        if worker and kind == "tool":
            self.steps += 1
            item = tool_item(event["name"], detail_for(event["name"], event.get("arguments")), "running", worker)
            self.add(item)
            self.open.append((item, time.monotonic()))

            return

        if worker:
            self.finish_tool(event)

            return

        self.waiting = None
        self.asked = None
        self.turned = time.monotonic()

        if kind == "waiting":
            self.waiting = {"reason": event.get("text") or "", "attempt": event.get("attempt"), "of": event.get("of"), "until": time.monotonic() + (event.get("seconds") or 0)}
            self.add({"kind": "say", "text": shorten(f"The model did not answer: {self.waiting['reason']} Trying again in {event.get('seconds')} seconds (try {event.get('attempt')} of {event.get('of')}).", SAY_CHARS)})

            return

        if kind == "model":
            self.asked = time.monotonic()

        if kind == "told":  # the user spoke to it while it worked, and it has now been given what they said
            self.add({"kind": "told", "text": shorten(event.get("text") or "", SAY_CHARS)})

            return

        if kind == "say":
            text = shorten(event.get("text") or "", SAY_CHARS)

            if text:
                self.add({"kind": "say", "text": text})
        elif kind == "tool":
            self.steps += 1
            self.tool = event["name"]
            self.detail = detail_for(event["name"], event.get("arguments"))
            item = tool_item(self.tool, self.detail, "running")
            self.add(item)
            self.open.append((item, time.monotonic()))
        elif kind == "result":
            self.finish_tool(event)
        else:
            self.tool = None
            self.detail = None

    def finish_tool(self, event):
        """Marks a call finished. Several calls can be running at once, so the result is matched to its own call: the
        oldest one still running with the same tool and the same detail."""
        name = event["name"]
        detail = detail_for(name, event.get("arguments"))
        ok, note = outcome_for(name, event.get("result"))
        worker = event.get("worker")
        same_tool = [entry for entry in self.open if entry[0]["tool"] == name and entry[0].get("worker") == worker]
        found = next((entry for entry in same_tool if entry[0]["detail"] == detail), same_tool[0] if same_tool else None)

        if found is not None:
            self.open.remove(found)
            item, began = found
            seconds = time.monotonic() - began
        else:
            # A call that never started, because it was refused or malformed
            self.steps += 1
            item = tool_item(name, detail, "running", worker)
            self.add(item)
            seconds = 0

        item["status"] = "exited" if ok is None else "ok" if ok else "failed"
        item["note"] = note
        item["seconds"] = round(seconds, 1)

        if name == "run_command" and (touched := files_in(event.get("result"))):
            item["files"] = touched  # the files the command made or changed, so the feed can name them
        mine = [entry[0] for entry in self.open if not entry[0].get("worker")]
        still = mine[-1] if mine else None  # what the run line shows while other calls of the agent's own are still going
        self.tool = still["tool"] if still else None
        self.detail = still["detail"] if still else None

    def snapshot(self):
        return {
            "running": True,
            "steps": self.steps,
            "tool": self.tool,
            "detail": self.detail,
            "seconds": int(time.monotonic() - self.started),
            "step_seconds": int(time.monotonic() - next((began for item, began in reversed(self.open) if not item.get("worker")), self.asked or self.turned)),  # how long the thing in hand has taken, apart from the whole run
            **({"waiting": {**{key: self.waiting[key] for key in ("reason", "attempt", "of")}, "retry_in": max(0, int(self.waiting["until"] - time.monotonic()))}} if self.waiting else {}),
            **({"asked": int(time.monotonic() - self.asked)} if self.asked is not None and not any(not item.get("worker") for item, _ in self.open) else {}),
            "events": [dict(item) for item in self.events[-LIVE_EVENTS:]],
            **({"workflow": self.workflow.state()} if self.workflow is not None else {}),
            **({"team": self.team.state()} if self.team is not None and self.team.parts else {}),
            **({"helpers": self.helpers.state()} if self.helpers is not None and self.helpers.board else {}),
        }

    def report(self, name, result):
        """One line saying where the time went, for the terminal the server runs in. Never worth failing a chat over."""
        trace = getattr(result, "trace", None) or []
        model = [item["seconds"] for item in trace if item["kind"] == "model"]
        tools = [item["seconds"] for item in trace if item["kind"] == "tool"]
        used = [item["usage"] for item in trace if item["kind"] == "model" and item.get("usage")]
        fresh = sum(use["input"] for use in used)

        if fresh:
            cached = sum(use["cached"] for use in used)
            LOG.info(
                "%s tokens: %d in (%d cached, %d%%), %d out",
                name, fresh, cached, round(100 * cached / fresh), sum(use["output"] for use in used),
            )

        LOG.info(
            "%s finished in %.1fs: %d model calls took %.1fs, %d tool calls took %.1fs",
            name, time.monotonic() - self.started, len(model), sum(model), len(tools), sum(tools),
        )

    def log(self):
        """Everything this run did, kept with the reply so it can be looked at afterwards."""
        return {
            "seconds": int(time.monotonic() - self.started),
            "steps": self.steps,
            "events": [dict(item) for item in self.events],
        }


MOST_TOLD = 4000


def hear(run, text):
    """Leaves a message from the user for a run that is under way. Its next step takes it, so the agent hears it as soon
    as whatever it is doing now has finished, without being stopped."""
    text = (text or "").strip()[:MOST_TOLD]

    if not text:
        raise ValueError("Say something to tell the agent.")

    run.inbox.append(text)

    return len(run.inbox)


def heard(run):
    """Hands over what the user has said since the run last looked, and empties it."""
    said, run.inbox[:] = list(run.inbox), []

    return said


class Runs:
    """The run in progress for each agent. Kept in memory, so it covers one server process."""

    def __init__(self):
        self.items = {}

    def start(self, agent_id):
        run = Run()
        self.items[agent_id] = run

        return run

    def finish(self, agent_id, run):
        if self.items.get(agent_id) is run:
            del self.items[agent_id]

    def current(self, agent_id):
        return self.items.get(agent_id)


runs = Runs()
