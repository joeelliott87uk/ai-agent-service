"""The debugger: run a file or a test, stop it at a line, and look at what it holds.

A language is debugged through its debug adapter, a small program that speaks the Debug Adapter Protocol, the same one
editors use. Which adapter, and how it is told what to run, is a row in ADAPTERS, so another language is another row.
This file is the other side of that conversation: it starts the adapter, sets the breakpoints, and keeps what the
adapter says (stopped here, printed this, ended) for the page to ask about.

One thing is debugged at a time in a project. What the program prints comes here, to the debug console, and not to a
terminal, because the adapter is what runs it.
"""

import json
import shlex
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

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
    # The program runs in a terminal tab, so what it prints is there and it can be typed into when it asks for something
    base = {"type": "python", "request": "launch", "console": "integratedTerminal", "justMyCode": True, "cwd": str(top)}

    if "file" in target:
        file = (top / target["file"]).resolve()

        folder = (top / target["folder"]).resolve() if "folder" in target else top

        return {**base, "name": file.name, "program": str(file), "args": list(target.get("args", [])), "cwd": str(folder), "python": [own_python(file.parent, top)[1]]}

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

def node_ready():
    import shutil

    return shutil.which("node") is not None


# A language's debugger. "session" makes what holds one run of it: Session speaks the Debug Adapter Protocol to the
# program named by "adapter", and NodeSession speaks to Node's own inspector, which every Node has built in
ADAPTERS = (
    {"id": "python", "title": "Python", "ends": (".py",), "adapter": lambda: [sys.executable, "-m", "debugpy.adapter"], "ready": has_debugpy,
     "missing": "The Python debugger is not installed in this app's Python yet. Restart the app with start.bat to install it.",
     "session": lambda project, adapter, target, name: Session(project, adapter, python_launch(Path(project.path).resolve(), target), name),
     "summaries": SUMMARIES, "errors": {"uncaught": ["uncaught"], "all": ["raised", "uncaught"], "none": []}},
    {"id": "node", "title": "Node", "ends": (".js", ".mjs", ".cjs", ".ts", ".mts"), "ready": node_ready,
     "missing": "Node is needed to debug that file, and it is not on this computer.",
     "session": lambda project, adapter, target, name: NodeSession(project, adapter, target, name),
     "summaries": {}, "errors": {"uncaught": "uncaught", "all": "all", "none": "none"}},
)


def adapter_for(path):
    return next((adapter for adapter in ADAPTERS if path.lower().endswith(adapter["ends"])), None)


def debugs_files():
    return [end for adapter in ADAPTERS for end in adapter["ends"]]


class Session:
    def __init__(self, project, adapter, launch, name):
        self.project_id = project.id
        self.project = SimpleNamespace(id=project.id, path=project.path)  # what a terminal is started with, kept apart from the database's row
        self.terminal = None  # the terminal the program runs in, once the adapter has asked for one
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
        elif kind == "request":  # the adapter asking this side to do something
            answer = {"seq": 0, "type": "response", "request_seq": message.get("seq"), "command": message.get("command")}

            if message.get("command") == "runInTerminal":
                try:
                    self.run_in_terminal(message.get("arguments") or {})
                    self.send({**answer, "success": True, "body": {}})
                except (terminals.Refused, OSError, ValueError) as error:
                    self.send({**answer, "success": False, "message": str(error)})
            else:
                self.send({**answer, "success": False, "message": "Not supported here."})

    def run_in_terminal(self, asked):
        """Runs what the adapter asks for in a terminal tab of the project: that is the program, started so that the
        adapter can hold it. The words are the adapter's own, each quoted as this computer's shell reads them."""
        words = [str(word) for word in asked.get("args") or []]

        if not words:
            raise ValueError("The debugger asked for nothing to be run.")

        try:
            inside = Path(asked.get("cwd") or self.top).resolve().relative_to(self.top).as_posix()
        except ValueError:
            inside = ""

        command = subprocess.list2cmdline(words) if terminals.WINDOWS else shlex.join(words)
        settings = {str(name): str(value) for name, value in (asked.get("env") or {}).items() if value is not None}

        self.terminal = terminals.start(self.project, run=command, inside="" if inside == "." else inside, name=f"Debug {self.name}"[:60], settings=settings).id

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
        self.ask("initialize", {"clientID": "ai-agent-service", "adapterID": self.adapter["id"], "linesStartAt1": True, "columnsStartAt1": True, "pathFormat": "path", "supportsVariableType": True, "supportsRunInTerminalRequest": True})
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
                path, mine = shown_path(self.top, (frame.get("source") or {}).get("path") or "")
                frames.append({"id": frame["id"], "name": frame.get("name") or "", "path": path, "line": frame.get("line") or 0, "mine": mine and bool(path)})

            self.frames = frames

        return self.frames

    def state(self, since=0):
        start = max(0, since - self.dropped)

        return {
            "status": self.status, "name": self.name, "language": self.adapter["id"], "code": self.code,
            "reason": (self.stopped or {}).get("reason", ""), "text": (self.stopped or {}).get("text", ""),
            "frames": self.where(), "output": self.output[start:], "output_at": self.dropped + len(self.output), "breakpoints": self.breakpoints, "terminal": self.terminal,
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


class NodeSession:
    """One run of a Node program under its own inspector. Node is started so that it waits, in a terminal tab, and
    this talks to it over the socket it opens: the same protocol a browser's developer tools use. It gives the page
    the same things Session does, so the page does not know which it is talking to."""

    def __init__(self, project, adapter, target, name):
        self.project_id = project.id
        self.project = SimpleNamespace(id=project.id, path=project.path)
        self.top = Path(project.path).resolve()
        self.adapter = adapter
        self.target = target
        self.name = name
        self.status = "starting"
        self.stopped = None
        self.frames = []  # where it is stopped, as the inspector gave it
        self.calls = []  # the inspector's own record of each call there, by the place it has in frames
        self.things = {}  # the number the page knows a thing by -> the inspector's name for it
        self.output = []
        self.dropped = 0
        self.code = None
        self.breakpoints = {}
        self.points = {}  # path -> the inspector's ids of the breakpoints set there
        self.wanted = {}  # path -> the breakpoints asked for there, as the page gave them
        self.entries = {}  # path -> the breakpoint put at the top of a file whose map is not known yet
        self.scripts = {}  # the inspector's id of a script -> the file it is, and the map back to what was written
        self.maps = {}  # a file as it was written -> the map from its lines to the lines Node runs
        self.terminal = None
        self.link = None
        self.seq = 0
        self.waiting = {}
        self.lock = threading.Lock()
        self.first = True  # Node stops before the first line, to be told the breakpoints: that stop is not shown
        self.at_first = threading.Event()
        self.stepping = None  # the step into a call that is under way, and where it started from

    # --- the conversation ---------------------------------------------------------------------------------------

    def ask(self, method, params=None, seconds=ANSWER_SECONDS):
        with self.lock:
            self.seq += 1
            number = self.seq
            answer = {"done": threading.Event(), "message": None}
            self.waiting[number] = answer

            try:
                self.link.send(json.dumps({"id": number, "method": method, "params": params or {}}))
            except Exception:
                raise DebugError("The debugger has stopped.")

        if not answer["done"].wait(seconds):
            raise DebugError(f"The debugger did not answer ({method}).")

        message = answer["message"]

        if message is None or "error" in message:
            raise DebugError(((message or {}).get("error") or {}).get("message") or "The debugger has stopped.")

        return message.get("result") or {}

    def listen(self):
        try:
            for raw in self.link:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue

                if "id" in message:
                    answer = self.waiting.pop(message["id"], None)

                    if answer:
                        answer["message"] = message
                        answer["done"].set()
                else:
                    self.event(message.get("method"), message.get("params") or {})
        except Exception:
            pass
        finally:
            self.ended()

    def event(self, name, body):
        if name == "Debugger.scriptParsed":
            file = file_of_address(body.get("url") or "")

            if file:
                places = source_map(body.get("sourceMapURL") or "", file)
                self.scripts[body["scriptId"]] = {"file": file, "back": places}

                if places:
                    self.maps[file] = places
        elif name == "Debugger.paused":
            if self.first:  # the wait before the first line, which is when the breakpoints are set: not a stop to show
                self.at_first.set()
                return

            hit = body.get("hitBreakpoints") or []

            if hit and all(one in self.entries.values() for one in hit):  # the top of a file made from another: see `mapped`
                threading.Thread(target=self.mapped, args=(body,), daemon=True).start()
                return

            calls = body.get("callFrames") or []
            place = self.place_of(calls)

            # Stepping into a call can stop part of the way along the same line first. That is not somewhere new to
            # show: step again, a few times at most
            if self.stepping and self.stepping["from"] == place and self.stepping["tries"] < 4 and body.get("reason") in ("other", "step") and not body.get("hitBreakpoints"):
                self.stepping["tries"] += 1
                threading.Thread(target=self.again, daemon=True).start()
                return

            self.stepping = None
            self.calls = calls
            self.things = {}
            self.frames = [self.frame(index, call) for index, call in enumerate(self.calls[:MOST_FRAMES])]
            reason = body.get("reason") or ""
            said = ((body.get("data") or {}).get("description") or "").splitlines()
            self.stopped = {"reason": "exception" if reason in ("exception", "promiseRejection") else "breakpoint" if body.get("hitBreakpoints") else "step" if reason in ("other", "step") else reason, "text": said[0] if said and reason in ("exception", "promiseRejection") else ""}
            self.status = "stopped"
        elif name == "Debugger.resumed":
            self.stopped, self.frames, self.calls, self.status = None, [], [], "running"
        elif name == "Debugger.breakpointResolved":
            for path, ids in self.points.items():
                if body.get("breakpointId") in ids:
                    self.breakpoints[path][ids.index(body["breakpointId"])]["verified"] = True
        elif name == "Runtime.executionContextDestroyed":
            self.ended()
            threading.Thread(target=self.let_go, daemon=True).start()  # Node waits to end until its debugger has gone

    def mapped(self, body):
        """Node has stopped at the top of a file that was made from another, such as TypeScript, where a breakpoint
        was put for this. Only now is the map between the two known, so the file's own breakpoints are set where they
        are meant. Then the program is let go, unless one of them is on this very line: then this is that stop."""
        calls = body.get("callFrames") or []
        script = self.scripts.get(((calls[0].get("location") or {}).get("scriptId")) if calls else None) or {}
        path = next((path for path in self.entries if str((self.top / path).resolve()) == script.get("file")), None)

        try:
            if path is not None:
                self.ask("Debugger.removeBreakpoint", {"breakpointId": self.entries.pop(path)})
                self.set_breakpoints(path, self.wanted.get(path, []))

                here = self.frame(0, calls[0])["line"]

                if any(int(line["line"]) == here and not line.get("condition") for line in self.wanted.get(path, [])):
                    return self.event("Debugger.paused", {**body, "hitBreakpoints": ["here"]})

            self.ask("Debugger.resume")
        except (DebugError, Refused):
            pass

    def place_of(self, calls):
        top = (calls[0].get("location") or {}) if calls else {}

        return (top.get("scriptId"), top.get("lineNumber"), len(calls))

    def again(self):
        try:
            self.ask("Debugger.stepInto")
        except DebugError:
            pass

    def let_go(self):
        try:
            self.link.close()
        except Exception:
            pass

    def frame(self, index, call):
        place = call.get("location") or {}
        script = self.scripts.get(place.get("scriptId")) or {}
        file = script.get("file") or file_of_address(call.get("url") or "")
        line = written_line(script.get("back") or [], place.get("lineNumber") or 0, place.get("columnNumber") or 0)
        path, mine = shown_path(self.top, file) if file else (call.get("url") or "", False)

        return {"id": index, "name": call.get("functionName") or "(top of the file)", "path": path, "line": line, "mine": mine and "node_modules" not in path.split("/")}

    def ended(self):
        self.status = "ended"
        self.stopped, self.frames, self.calls = None, [], []

        for answer in list(self.waiting.values()):
            answer["done"].set()

    # --- starting and stopping ----------------------------------------------------------------------------------

    def start(self, breakpoints, on_error):
        from websockets.sync.client import connect

        file = (self.top / self.target["file"]).resolve()
        typescript = file.suffix in (".ts", ".mts")

        if typescript and not (self.top / "node_modules" / "tsx").is_dir() and not (file.parent / "node_modules" / "tsx").is_dir():
            raise DebugError("TypeScript is debugged through tsx, which this project does not have. Add tsx with Packages, beside the Run button, and try again.")

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        words = ["node", f"--inspect-brk=127.0.0.1:{port}", *(["--import", "tsx"] if typescript else []), str(file), *self.target.get("args", [])]
        command = subprocess.list2cmdline(words) if terminals.WINDOWS else shlex.join(words)

        try:
            self.terminal = terminals.start(self.project, run=command, inside=self.target.get("folder", ""), name=f"Debug {self.name}"[:60]).id
        except terminals.Refused as error:
            raise DebugError(str(error))

        address, until = None, time.monotonic() + START_SECONDS

        while address is None and time.monotonic() < until:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1) as answer:
                    address = json.loads(answer.read())[0]["webSocketDebuggerUrl"]
            except (OSError, ValueError, LookupError):
                time.sleep(0.1)

        if address is None:
            raise DebugError("Node did not start the program. Its terminal says why.")

        self.link = connect(address, max_size=None, open_timeout=ANSWER_SECONDS)
        threading.Thread(target=self.listen, daemon=True).start()

        self.ask("Runtime.enable")
        self.ask("Debugger.enable")
        self.ask("Debugger.setPauseOnExceptions", {"state": self.adapter["errors"].get(on_error, "uncaught")})

        # Node is let go as far as the first line of the program and waits there. By then it has read the file, and for
        # TypeScript the map from the lines that were written to the lines it runs, so breakpoints land where they are meant
        self.ask("Runtime.runIfWaitingForDebugger")

        if not self.at_first.wait(START_SECONDS):
            raise DebugError("Node did not get as far as the program. Its terminal says why.")

        for path, lines in breakpoints.items():
            self.set_breakpoints(path, lines)

        self.first = False
        self.ask("Debugger.resume")

        if self.status == "starting":
            self.status = "running"

    def close(self):
        try:
            if self.link is not None:
                self.link.close()
        except Exception:
            pass

        if self.terminal:
            try:
                found = terminals.find(self.project_id, self.terminal)

                if not found.ended:
                    terminals.close(found)
            except LookupError:
                pass

        self.ended()

    # --- what the page asks for ---------------------------------------------------------------------------------------

    def set_breakpoints(self, path, lines):
        file = (self.top / path).resolve()

        if not file.is_relative_to(self.top):
            raise Refused("That file is not in the project.")

        self.wanted[path] = lines

        for old in self.points.pop(path, []):
            try:
                self.ask("Debugger.removeBreakpoint", {"breakpointId": old})
            except DebugError:
                pass

        made, ids = [], []

        # A file that Node runs from something made of it (TypeScript) has its lines somewhere else, and where is only
        # known once Node has read it. Until then one breakpoint is put at its top, and its own are set there: see `mapped`
        if file.suffix in MADE_FROM and str(file) not in self.maps:
            if path not in self.entries and lines:
                self.entries[path] = self.ask("Debugger.setBreakpointByUrl", {"url": file.as_uri(), "lineNumber": 0, "columnNumber": 0}).get("breakpointId")

            self.points[path], self.breakpoints[path] = [], [{"line": int(line["line"]), "verified": True, "message": ""} for line in lines]
            return

        for line in lines:
            runs_line, runs_column = runs_at(self.maps.get(str(file)) or [], int(line["line"]))
            found = self.ask("Debugger.setBreakpointByUrl", {"url": file.as_uri(), "lineNumber": runs_line, "columnNumber": runs_column, **({"condition": line["condition"]} if line.get("condition") else {})})
            ids.append(found.get("breakpointId"))
            made.append({"line": int(line["line"]), "verified": bool(found.get("locations")) or self.first, "message": ""})

        self.points[path], self.breakpoints[path] = ids, made

    def state(self, since=0):
        if self.terminal and self.code is None:
            try:
                found = terminals.find(self.project_id, self.terminal)

                if found.ended:
                    self.code = found.code
            except LookupError:
                pass

        return {
            "status": self.status, "name": self.name, "language": self.adapter["id"], "code": self.code,
            "reason": (self.stopped or {}).get("reason", ""), "text": (self.stopped or {}).get("text", ""),
            "frames": self.frames, "output": [], "output_at": 0, "breakpoints": self.breakpoints, "terminal": self.terminal,
        }

    def where(self):
        return self.frames

    def do(self, what):
        commands = {"continue": "Debugger.resume", "over": "Debugger.stepOver", "into": "Debugger.stepInto", "out": "Debugger.stepOut", "pause": "Debugger.pause"}

        if what == "stop":
            return self.close()

        if what not in commands:
            raise Refused("That is not something the debugger does.")

        if what != "pause" and self.status != "stopped":
            raise Refused("The program is not stopped.")

        if what != "pause":  # it is running again from now, whatever it says next
            self.stepping = {"from": self.place_of(self.calls), "tries": 0} if what == "into" else None
            self.stopped, self.frames, self.calls, self.status = None, [], [], "running"

        self.ask(commands[what])

    def known(self, thing):
        """The number the page is given for a thing it can open."""
        number = len(self.things) + 1
        self.things[number] = thing

        return number

    def scopes(self, frame):
        if not 0 <= frame < len(self.calls):
            raise Refused("That call is no longer there.")

        names = {"local": "Locals", "closure": "Closure", "block": "Block", "module": "Module", "script": "Script", "global": "Globals", "catch": "Catch"}

        return [{"name": names.get(scope.get("type"), scope.get("type") or ""), "ref": self.known(scope["object"]["objectId"]), "expensive": scope.get("type") == "global"} for scope in self.calls[frame].get("scopeChain") or [] if (scope.get("object") or {}).get("objectId")]

    def shown(self, value):
        """A value as the page shows it, and the number to open it by when it has parts."""
        if not value:
            return "undefined", "undefined", 0

        kind = value.get("subtype") or value.get("type") or ""
        text = value.get("description") if "description" in value else json.dumps(value.get("value")) if "value" in value else kind
        text = json.dumps(value["value"]) if value.get("type") == "string" else text

        return str(text)[:VALUE_CHARS], kind, self.known(value["objectId"]) if value.get("objectId") and value.get("type") in ("object", "function") else 0

    def variables(self, ref, frame=None):
        thing = self.things.get(ref)

        if thing is None:
            raise Refused("That is no longer there to open. The program has moved on.")

        found = self.ask("Runtime.getProperties", {"objectId": thing, "ownProperties": True, "generatePreview": False}).get("result") or []
        shown = []

        for part in found[:MOST_VARIABLES]:
            if "value" not in part:
                continue

            text, kind, opens = self.shown(part["value"])
            shown.append({"name": part.get("name") or "", "value": text, "type": kind, "ref": opens})

        return shown

    def evaluate(self, expression, frame=None, context="repl"):
        if self.status != "stopped" or not self.calls:
            raise Refused("The program is not stopped, so there is nothing to work that out in.")

        call = self.calls[frame if frame is not None and 0 <= frame < len(self.calls) else 0]

        try:
            # A value that is only watched is worked out in a way that refuses to change anything
            found = self.ask("Debugger.evaluateOnCallFrame", {"callFrameId": call["callFrameId"], "expression": expression, "generatePreview": False, "throwOnSideEffect": context == "watch"})
        except DebugError as error:
            raise Refused(str(error))

        if found.get("exceptionDetails"):
            said = (found["exceptionDetails"].get("exception") or {}).get("description") or found["exceptionDetails"].get("text") or "It could not be worked out."

            raise Refused(said.splitlines()[0])

        text, kind, opens = self.shown(found.get("result"))

        return {"result": text, "type": kind, "ref": opens}


def shown_path(top, path):
    """A file as the page knows it: from the top of the project when it is in it, and whole when it is not."""
    try:
        return Path(path).resolve().relative_to(top).as_posix(), True
    except (ValueError, OSError):
        return path, False


def file_of_address(address):
    """The file a file:// address names, or None for anything else, such as Node's own parts."""
    if not address.startswith("file://"):
        return None

    from urllib.parse import unquote, urlparse

    path = unquote(urlparse(address).path)

    return str(Path(path[1:] if terminals.WINDOWS and path.startswith("/") else path))


MADE_FROM = (".ts", ".mts", ".tsx")  # files Node does not run as they were written
VLQ = {letter: number for number, letter in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")}


def source_map(address, file):
    """For a script made from another file (TypeScript), each place in what Node runs with the line of what was
    written that it came from, in order: (line run, column, line written), the first two counted from 0 and the last
    from 1. It comes inside the script, as a source map. An empty answer means the script is what was written. Columns
    matter because what Node runs may be the whole program on one line."""
    import base64

    if not address.startswith("data:") or "base64," not in address:
        return []

    try:
        found = json.loads(base64.b64decode(address.split("base64,", 1)[1]))
        mappings = found["mappings"]
    except (ValueError, KeyError, TypeError):
        return []

    places, written = [], 0

    for ran, line in enumerate(mappings.split(";")):
        column = 0

        for segment in line.split(","):
            fields, value, shift = [], 0, 0

            for letter in segment:
                digit = VLQ.get(letter)

                if digit is None:
                    break

                value += (digit & 31) << shift

                if digit & 32:
                    shift += 5
                else:
                    fields.append(-(value >> 1) if value & 1 else value >> 1)
                    value, shift = 0, 0

            if fields:
                column += fields[0]

            if len(fields) >= 4:
                written += fields[2]
                places.append((ran, column, written + 1))

    return places


def written_line(places, ran, column):
    """The line that was written for a place Node is at. Without a map, it is the same line."""
    if not places:
        return ran + 1

    import bisect

    index = bisect.bisect_right(places, (ran, column, float("inf"))) - 1

    return places[index][2] if index >= 0 else places[0][2]


def runs_at(places, line):
    """Where in what Node runs a line that was written begins: its line and column, counted from 0."""
    return next(((ran, column) for ran, column, written in places if written == line), (line - 1, 0))


def of(project):
    return sessions.get(project.id)


def state(project, since=0):
    session = of(project)

    return {**(session.state(since) if session else {"status": "none"}), "files": debugs_files(), "servers": servers_to_debug(project)}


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

    return started(project, adapter["session"](project, adapter, {"file": path}, file.name), breakpoints or {}, on_error)


def server_target(project, server):
    """How a server of the project is started under the debugger, from the command that starts it, or None when it is
    not one that can be. It is started without its own reloading, which would hand the work to a second program the
    debugger is not holding."""
    try:
        words = shlex.split(server["command"].replace("{port}", "0"), posix=not terminals.WINDOWS)
    except ValueError:
        return None

    if len(words) < 2 or not Path(words[0].strip('"')).name.lower().startswith("python"):
        return None

    folder = server.get("runs_in") if server.get("runs_in") is not None else server.get("folder", "")
    leave = {"--reload", "--debug"}

    if words[1] == "-m" and len(words) >= 3:
        return {"name": server["name"], "folder": folder, "module": words[2], "args": [word for word in words[3:] if word not in leave]}

    if words[1].endswith(".py"):
        return {"name": server["name"], "folder": folder, "file": f"{folder}/{words[1]}".lstrip("/"), "args": [word for word in words[2:] if word not in leave] + (["--noreload"] if "runserver" in words else [])}

    return None


def servers_to_debug(project):
    from app.runtime import servers

    return [{"key": server["key"], "name": server["name"] + (f" ({server['folder']})" if server["folder"] else "")} for server in servers.found_in(project) if server_target(project, server)]


def start_server(project, key, breakpoints=None, on_error="uncaught"):
    """Starts one of the project's servers under the debugger, in place of the one that is running if it is."""
    from app.runtime import servers

    server = servers.one(project, key)
    target = server_target(project, server)

    if target is None:
        raise Refused("That server cannot be started under the debugger yet. Python servers can.")

    servers.stop(project, key)
    port = str(servers.free_port())
    target = {**target, "args": [port if word == "0" else word for word in target["args"]]}
    adapter = checked(adapter_for("x.py"))
    session = started(project, adapter["session"](project, adapter, target, server["name"]), breakpoints or {}, on_error)

    if session.terminal:  # the Servers panel and the live view find it by its terminal, the same as when it is started plainly
        servers.running[(project.id, key)] = (session.terminal, "running")

    return session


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
    target = {"name": known["name"], "folder": tests["folder"], "module": "pytest", "args": [known["id"], "-q", "-p", "no:cacheprovider"]}

    return started(project, adapter["session"](project, adapter, target, known["name"]), breakpoints or {}, on_error)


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
