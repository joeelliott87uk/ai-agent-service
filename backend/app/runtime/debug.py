"""The debugger: run a file or a test, stop it at a line, and look at what it holds.

A language is debugged through its debug adapter, a small program that speaks the Debug Adapter Protocol, the same one
editors use. Which adapter, and how it is told what to run, is a row in ADAPTERS, so another language is another row.
This file is the other side of that conversation: it starts the adapter, sets the breakpoints, and keeps what the
adapter says (stopped here, printed this, ended) for the page to ask about.

One thing is debugged at a time in a project. What the program prints comes here, to the debug console, and not to a
terminal, because the adapter is what runs it.
"""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.runtime import terminals
from app.runtime.servers import Refused, own_python

START_SECONDS = 25  # how long an adapter has to start the program
ANSWER_SECONDS = 15  # how long it has to answer one question
MOST_OUTPUT = 4000  # pieces of what the program printed that are kept
MOST_VARIABLES = 300  # how many of a thing's parts are shown
MOST_FRAMES = 60
MOST_SUMMARIES = 25  # how many values in one list are asked for their summary
VALUE_CHARS = 2000

sessions = {}  # project id -> the Session debugging in it
guard = threading.Lock()


class DebugError(Exception):
    """The adapter said no, or did not answer."""


def has_debugpy():
    try:
        import debugpy  # noqa: F401

        return True
    except ImportError:
        return False


def python_launch(top, target):
    """What debugpy is told to run. The program runs on the project's own Python; debugpy itself is this app's."""
    base = {"type": "python", "request": "launch", "console": "internalConsole", "redirectOutput": True, "justMyCode": True, "cwd": str(top)}

    if "file" in target:
        file = (top / target["file"]).resolve()

        return {**base, "name": file.name, "program": str(file), "python": [own_python(file.parent, top)[1]]}

    folder = (top / target.get("folder", "")).resolve()

    return {**base, "name": target["name"], "module": target["module"], "args": list(target.get("args", [])), "cwd": str(folder), "python": [own_python(folder, top)[1]]}


# How a value of a type is put in a few words, by the type's name: an expression, with NAME standing for the value.
# It is what makes a tensor read as its shape and where it lives, and not as a wall of numbers
SUMMARIES = {
    "Tensor": "f\"{tuple(NAME.shape)} {NAME.dtype} on {NAME.device}\"",
    "Parameter": "f\"{tuple(NAME.shape)} {NAME.dtype} on {NAME.device}\"",
    "ndarray": "f\"{NAME.shape} {NAME.dtype}\"",
    "DataFrame": "f\"{NAME.shape[0]} rows, {NAME.shape[1]} columns\"",
    "Series": "f\"{NAME.shape[0]} values, {NAME.dtype}\"",
}

ADAPTERS = (
    {"id": "python", "title": "Python", "ends": (".py",), "adapter": lambda: [sys.executable, "-m", "debugpy.adapter"], "ready": has_debugpy,
     "missing": "The Python debugger is not installed in this app's Python yet. Restart the app with start.bat to install it.",
     "launch": python_launch, "summaries": SUMMARIES, "errors": {"uncaught": ["uncaught"], "all": ["raised", "uncaught"], "none": []}},
)


def adapter_for(path):
    return next((adapter for adapter in ADAPTERS if path.lower().endswith(adapter["ends"])), None)


def debugs_files():
    return [end for adapter in ADAPTERS for end in adapter["ends"]]


class Session:
    def __init__(self, project, adapter, launch, name):
        self.project_id = project.id
        self.top = Path(project.path).resolve()
        self.adapter = adapter
        self.launch = launch
        self.name = name
        self.status = "starting"  # then running, stopped and ended
        self.stopped = None  # why and where it is stopped: the thread, the reason and what was said
        self.frames = None  # where it is stopped, asked for once each time it stops
        self.output = []
        self.dropped = 0  # pieces of output let go from the front, so a place in it stays the same place
        self.code = None
        self.breakpoints = {}  # path in the project -> what the adapter made of each breakpoint there
        self.seq = 0
        self.waiting = {}  # the number of a question -> where its answer is put
        self.ready = threading.Event()  # the adapter is ready to be told the breakpoints
        self.lock = threading.Lock()
        self.writing = threading.Lock()
        self.process = subprocess.Popen(adapter["adapter"](), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=str(self.top), env=terminals.clean_environment(self.top))
        threading.Thread(target=self.listen, daemon=True).start()

    # --- the conversation ---------------------------------------------------------------------------------------

    def send(self, message):
        body = json.dumps(message).encode("utf-8")

        try:
            with self.writing:  # the thread that listens answers the adapter too, and two writers must not mix
                self.process.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
                self.process.stdin.flush()
        except (OSError, ValueError):
            raise DebugError("The debugger has stopped.")

    def ask(self, command, arguments=None, wait=True, seconds=ANSWER_SECONDS):
        """Asks the adapter something and returns its answer. Never called from the thread that listens."""
        with self.lock:
            self.seq += 1
            number = self.seq
            answer = {"done": threading.Event(), "message": None}
            self.waiting[number] = answer
            self.send({"seq": number, "type": "request", "command": command, "arguments": arguments or {}})

        if not wait:
            return answer

        return self.answer_of(answer, command, seconds)

    def answer_of(self, answer, command, seconds=ANSWER_SECONDS):
        if not answer["done"].wait(seconds):
            raise DebugError(f"The debugger did not answer ({command}).")

        message = answer["message"]

        if message is None or not message.get("success"):
            raise DebugError((message or {}).get("message") or "The debugger has stopped.")

        return message.get("body") or {}

    def listen(self):
        stream = self.process.stdout

        try:
            while True:
                length = None

                while True:
                    line = stream.readline()

                    if not line:
                        return

                    if line in (b"\r\n", b"\n"):
                        break

                    name, _, value = line.decode("ascii", "replace").partition(":")

                    if name.strip().lower() == "content-length":
                        length = int(value.strip())

                if length is None:
                    continue

                try:
                    self.heard(json.loads(stream.read(length).decode("utf-8", "replace")))
                except ValueError:
                    continue
        finally:
            self.ended()

    def heard(self, message):
        kind = message.get("type")

        if kind == "response":
            answer = self.waiting.pop(message.get("request_seq"), None)

            if answer:
                answer["message"] = message
                answer["done"].set()
        elif kind == "event":
            self.event(message.get("event"), message.get("body") or {})
        elif kind == "request":  # the adapter asking this side to do something, such as open a terminal: not offered
            self.send({"seq": 0, "type": "response", "request_seq": message.get("seq"), "command": message.get("command"), "success": False, "message": "Not supported here."})

    def event(self, name, body):
        if name == "initialized":
            self.ready.set()
        elif name == "stopped":
            self.stopped = {"thread": body.get("threadId"), "reason": body.get("reason") or "", "text": body.get("text") or body.get("description") or ""}
            self.frames = None
            self.status = "stopped"
        elif name == "continued":
            self.stopped, self.frames, self.status = None, None, "running"
        elif name == "output" and body.get("category") in (None, "stdout", "stderr", "console", "important"):
            self.say(body.get("output") or "", "error" if body.get("category") == "stderr" else "out")
        elif name == "exited":
            self.code = body.get("exitCode")
        elif name == "terminated":
            self.ended()

    def say(self, text, kind="out"):
        if not text:
            return

        self.output.append({"kind": kind, "text": text})

        if len(self.output) > MOST_OUTPUT:
            self.dropped += len(self.output) - MOST_OUTPUT
            del self.output[:len(self.output) - MOST_OUTPUT]

    def ended(self):
        self.status = "ended"
        self.stopped = self.frames = None
        self.ready.set()

        for answer in list(self.waiting.values()):
            answer["done"].set()

    # --- starting and stopping ----------------------------------------------------------------------------------

    def start(self, breakpoints, on_error):
        self.ask("initialize", {"clientID": "ai-agent-service", "adapterID": self.adapter["id"], "linesStartAt1": True, "columnsStartAt1": True, "pathFormat": "path", "supportsVariableType": True})
        launching = self.ask("launch", self.launch, wait=False)

        if not self.ready.wait(START_SECONDS) or self.status == "ended":
            said = (launching["message"] or {}).get("message") if launching["done"].is_set() else None

            raise DebugError(said or "The debugger did not start the program.")

        for path, lines in breakpoints.items():
            self.set_breakpoints(path, lines)

        self.ask("setExceptionBreakpoints", {"filters": self.adapter["errors"].get(on_error, self.adapter["errors"]["uncaught"])})
        self.ask("configurationDone")
        self.answer_of(launching, "launch", START_SECONDS)

        if self.status == "starting":
            self.status = "running"

    def close(self):
        try:
            if self.status != "ended":
                self.ask("disconnect", {"terminateDebuggee": True}, seconds=3)
        except DebugError:
            pass

        try:
            self.process.kill()
        except OSError:
            pass

        self.ended()

    # --- what the page asks for ---------------------------------------------------------------------------------------

    def shown_path(self, path):
        """A file as the page knows it: from the top of the project when it is in it, and whole when it is not."""
        try:
            return Path(path).resolve().relative_to(self.top).as_posix(), True
        except (ValueError, OSError):
            return path, False

    def set_breakpoints(self, path, lines):
        """Tells the adapter every breakpoint of one file, which replaces the ones it had for it."""
        file = (self.top / path).resolve()

        if not file.is_relative_to(self.top):
            raise Refused("That file is not in the project.")

        asked = [{"line": int(line["line"]), **({"condition": line["condition"]} if line.get("condition") else {})} for line in lines]
        made = self.ask("setBreakpoints", {"source": {"path": str(file)}, "breakpoints": asked}).get("breakpoints") or []

        self.breakpoints[path] = [{"line": point.get("line") or asked[index]["line"], "verified": bool(point.get("verified")), "message": point.get("message") or ""} for index, point in enumerate(made[:len(asked)])]

    def where(self):
        """The call stack where it is stopped, the innermost call first."""
        if self.status != "stopped" or not self.stopped:
            return []

        if self.frames is None:
            try:
                found = self.ask("stackTrace", {"threadId": self.stopped["thread"], "startFrame": 0, "levels": MOST_FRAMES}).get("stackFrames") or []
            except DebugError:
                return []

            frames = []

            for frame in found:
                path, mine = self.shown_path((frame.get("source") or {}).get("path") or "")
                frames.append({"id": frame["id"], "name": frame.get("name") or "", "path": path, "line": frame.get("line") or 0, "mine": mine and bool(path)})

            self.frames = frames

        return self.frames

    def state(self, since=0):
        start = max(0, since - self.dropped)

        return {
            "status": self.status, "name": self.name, "language": self.adapter["id"], "code": self.code,
            "reason": (self.stopped or {}).get("reason", ""), "text": (self.stopped or {}).get("text", ""),
            "frames": self.where(), "output": self.output[start:], "output_at": self.dropped + len(self.output), "breakpoints": self.breakpoints,
        }

    def thread(self):
        if self.stopped and self.stopped.get("thread") is not None:
            return self.stopped["thread"]

        threads = self.ask("threads").get("threads") or []

        if not threads:
            raise Refused("The program has no thread running.")

        return threads[0]["id"]

    def do(self, what):
        commands = {"continue": "continue", "over": "next", "into": "stepIn", "out": "stepOut", "pause": "pause"}

        if what == "stop":
            return self.close()

        if what not in commands:
            raise Refused("That is not something the debugger does.")

        if what != "pause" and self.status != "stopped":
            raise Refused("The program is not stopped.")

        thread = self.thread()

        if what != "pause":  # it is running again from now: the adapter says so too, but only for some of these
            self.stopped, self.frames, self.status = None, None, "running"

        self.ask(commands[what], {"threadId": thread})

    def scopes(self, frame):
        return [{"name": scope.get("name") or "", "ref": scope.get("variablesReference") or 0, "expensive": bool(scope.get("expensive"))} for scope in self.ask("scopes", {"frameId": frame}).get("scopes") or []]

    def variables(self, ref, frame=None):
        """The parts of a thing. A value whose type has a summary is shown by it, when the frame it lives in is given."""
        found = self.ask("variables", {"variablesReference": ref, "start": 0, "count": MOST_VARIABLES}).get("variables") or []
        shown, asked = [], 0

        for variable in found[:MOST_VARIABLES]:
            value = variable.get("value") or ""
            summary = self.adapter["summaries"].get((variable.get("type") or "").split(".")[-1])

            if summary and frame is not None and variable.get("evaluateName") and asked < MOST_SUMMARIES:
                asked += 1

                try:
                    value = self.ask("evaluate", {"expression": summary.replace("NAME", f"({variable['evaluateName']})"), "frameId": frame, "context": "watch"}).get("result", value).strip("'\"")
                except DebugError:
                    pass

            shown.append({"name": variable.get("name") or "", "value": value[:VALUE_CHARS], "type": variable.get("type") or "", "ref": variable.get("variablesReference") or 0})

        return shown

    def evaluate(self, expression, frame=None, context="repl"):
        if self.status != "stopped":
            raise Refused("The program is not stopped, so there is nothing to work that out in.")

        try:
            found = self.ask("evaluate", {"expression": expression, "context": context, **({"frameId": frame} if frame is not None else {})})
        except DebugError as error:
            raise Refused(str(error))

        return {"result": (found.get("result") or "")[:VALUE_CHARS], "type": found.get("type") or "", "ref": found.get("variablesReference") or 0}


def of(project):
    return sessions.get(project.id)


def state(project, since=0):
    session = of(project)

    return {**(session.state(since) if session else {"status": "none"}), "files": debugs_files()}


def started(project, session, breakpoints, on_error):
    with guard:
        before = sessions.pop(project.id, None)

    if before:
        before.close()

    try:
        session.start(breakpoints, on_error)
    except (DebugError, Refused) as error:
        session.close()
        raise Refused(str(error))

    with guard:
        sessions[project.id] = session

    return session


def checked(adapter):
    if adapter is None:
        raise Refused("There is no debugger set up for that kind of file yet. Python has one.")

    if not adapter["ready"]():
        raise Refused(adapter["missing"])

    return adapter


def start_file(project, path, breakpoints=None, on_error="uncaught"):
    """Starts a file of the project under the debugger."""
    top = Path(project.path).resolve()
    path = path.strip().replace("\\", "/").lstrip("/")
    file = (top / path).resolve()

    if not file.is_relative_to(top) or not file.is_file():
        raise Refused("That file is not in the project.")

    adapter = checked(adapter_for(path))

    return started(project, Session(project, adapter, adapter["launch"](top, {"file": path}), file.name), breakpoints or {}, on_error)


def start_test(project, key, test, breakpoints=None, on_error="uncaught"):
    """Starts one test under the debugger. Only a test its set is known to have, so nothing the page sends is run as
    it came."""
    from app.runtime import test_tree

    tests = test_tree.one(project, key)
    known = test_tree.kept(project, key)["tests"].get(test)

    if known is None:
        raise Refused("That test is not known any more. Look for the tests again.")

    if tests["runner"]["id"] != "pytest":
        raise Refused(f"{tests['runner']['title']} tests cannot be debugged here yet. pytest ones can.")

    adapter = checked(adapter_for("x.py"))
    launch = adapter["launch"](Path(project.path).resolve(), {"name": known["name"], "folder": tests["folder"], "module": "pytest", "args": [known["id"], "-q", "-p", "no:cacheprovider"]})

    return started(project, Session(project, adapter, launch, known["name"]), breakpoints or {}, on_error)


def need(project):
    session = of(project)

    if session is None or session.status == "ended":
        raise Refused("Nothing is being debugged.")

    return session


def close_all(project_id=None):
    with guard:
        gone = [sessions.pop(key) for key in list(sessions) if project_id is None or key == project_id]

    for session in gone:
        session.close()


def told(project):
    """Where the program is stopped and what it holds there, for an agent that is helping with a bug."""
    session = of(project)

    if session is None:
        return "Nothing is being debugged. The user starts the debugger from the Code window."

    if session.status != "stopped":
        return f"{session.name} is {session.status}. It has to be stopped at a breakpoint for its values to be read."

    frames = session.where()
    lines = [f"{session.name} is stopped ({session.stopped['reason']}{': ' + session.stopped['text'] if session.stopped['text'] else ''})."]
    lines += [f"  {'>' if index == 0 else ' '} {frame['name']} at {frame['path']}:{frame['line']}" for index, frame in enumerate(frames[:15])]

    if frames:
        try:
            scope = next((scope for scope in session.scopes(frames[0]["id"]) if not scope["expensive"]), None)
            lines.append("Values there:")
            lines += [f"  {variable['name']} = {variable['value'][:300]} ({variable['type']})" for variable in (session.variables(scope["ref"], frames[0]["id"]) if scope else [])[:60] if not variable["name"].startswith("__")]
        except DebugError:
            pass

    return "\n".join(lines)


def agent_tools(engine, project_id):
    from sqlalchemy.orm import Session as Rows

    from app.persistence.models import Project
    from app.runtime.types import Tool

    def with_project(work):
        def run(**given):
            with Rows(engine) as own:
                project = own.get(Project, project_id)

                if project is None:
                    return "Error: the project is no longer open."

                try:
                    return work(project, **given)
                except Refused as error:
                    return f"Error: {error}"

        return run

    def debug_evaluate(project, expression):
        session = need(project)
        frames = session.where()

        return session.evaluate(expression, frames[0]["id"] if frames else None, context="watch")["result"]

    return [
        Tool(
            name="debug_state",
            description="See where the user's program is stopped in the debugger: the call stack and the values at that line. It works only while the user has the program stopped at a breakpoint.",
            parameters={"type": "object", "properties": {}},
            function=with_project(lambda project: told(project)),
            permission="read_file",
        ),
        Tool(
            name="debug_evaluate",
            description=(
                "Work out the value of an expression where the user's program is stopped in the debugger, such as len(rows) or batch.shape. "
                "The expression runs inside the user's program, so the user is asked first. Use one that only reads."
            ),
            parameters={"type": "object", "properties": {"expression": {"type": "string", "description": "The expression to work out."}}, "required": ["expression"]},
            function=with_project(debug_evaluate),
            permission="run_command",  # it runs code in the owner's program, which is what running a command is
            needs_approval=True,
        ),
    ]
