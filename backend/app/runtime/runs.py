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
    "download_repo": "repo", "start_server": "command", "screenshot_app": "path",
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
    """Whether a finished tool call worked, and a few words on why not."""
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
            return False, f"exit {code.group(1)}"

    return True, None


def tool_item(name, detail, status):
    return {"kind": "tool", "tool": name, "detail": detail, "status": status, "note": None, "seconds": None}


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
        self.events = []
        self.open = []  # the calls running right now, each with when it started
        self.workflow = None  # the workflow this run follows, when it follows one
        self.team = None  # the team this run leads, when it leads one

    def add(self, item):
        self.events.append(item)
        del self.events[:-MAX_EVENTS]

    def record(self, event):
        kind = event["kind"]
        self.waiting = None
        self.asked = None

        if kind == "waiting":
            self.waiting = {"reason": event.get("text") or "", "attempt": event.get("attempt"), "of": event.get("of"), "until": time.monotonic() + (event.get("seconds") or 0)}
            self.add({"kind": "say", "text": shorten(f"The model did not answer: {self.waiting['reason']} Trying again in {event.get('seconds')} seconds (try {event.get('attempt')} of {event.get('of')}).", SAY_CHARS)})

            return

        if kind == "model":
            self.asked = time.monotonic()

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
        same_tool = [entry for entry in self.open if entry[0]["tool"] == name]
        found = next((entry for entry in same_tool if entry[0]["detail"] == detail), same_tool[0] if same_tool else None)

        if found is not None:
            self.open.remove(found)
            item, began = found
            seconds = time.monotonic() - began
        else:
            # A call that never started, because it was refused or malformed
            self.steps += 1
            item = tool_item(name, detail, "running")
            self.add(item)
            seconds = 0

        item["status"] = "ok" if ok else "failed"
        item["note"] = note
        item["seconds"] = round(seconds, 1)
        still = self.open[-1][0] if self.open else None  # what the run line shows while other calls are still going
        self.tool = still["tool"] if still else None
        self.detail = still["detail"] if still else None

    def snapshot(self):
        return {
            "running": True,
            "steps": self.steps,
            "tool": self.tool,
            "detail": self.detail,
            "seconds": int(time.monotonic() - self.started),
            **({"waiting": {**{key: self.waiting[key] for key in ("reason", "attempt", "of")}, "retry_in": max(0, int(self.waiting["until"] - time.monotonic()))}} if self.waiting else {}),
            **({"asked": int(time.monotonic() - self.asked)} if self.asked is not None and not self.open else {}),
            "events": [dict(item) for item in self.events[-LIVE_EVENTS:]],
            **({"workflow": self.workflow.state()} if self.workflow is not None else {}),
            **({"team": self.team.state()} if self.team is not None and self.team.parts else {}),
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
