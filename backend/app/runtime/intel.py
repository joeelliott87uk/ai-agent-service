"""Code intelligence: the editor, and the agents, understanding the code in a project.

The understanding comes from language servers, the same programs other editors use: one for each language, started for
a project when a file of that language is first opened and stopped when it has not been used for a while. This module
runs them and speaks their protocol. So far it keeps what each one reports as wrong with the code, for the editor to
underline and the Problems list to show.

Nothing here knows one language from another. A language is one entry in a list: which files are its own, which
program is its server, how that program is installed, and any settings it should be given. The owner can add more.
"""
import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from app.runtime import outside, servers, terminals

LOG = logging.getLogger("uvicorn.error")

IDLE_SECONDS = 900  # a server nobody has asked anything of for this long is stopped
START_SECONDS = 30
MOST_OPEN = 60  # files kept open with one server
MOST_PROBLEMS = 2000
MOST_TEXT = 2_000_000  # a bigger file is not sent to a server
EXTRA = "LANGUAGE_SERVERS"  # more languages, set by the owner: "Name=.ext,.other=command with its arguments; ..."
KINDS = {1: "error", 2: "warning", 3: "info", 4: "hint"}

# Each language: the endings of its files, what the protocol calls each, the program that is its server and the words
# it is started with, the one command that installs it, and settings it is given when it asks, where {python} is the
# project's own Python so that the packages the project uses are found.
LANGUAGES = [
    {
        "id": "python", "title": "Python", "files": {".py": "python", ".pyi": "python"}, "program": "pyright-langserver", "words": ["--stdio"], "install": "npm install -g pyright",
        "settings": {"python": {"pythonPath": "{python}"}, "python.analysis": {"diagnosticMode": "workspace", "autoSearchPaths": True, "useLibraryCodeForTypes": True}},
    },
    {
        "id": "typescript", "title": "TypeScript and JavaScript",
        "files": {".ts": "typescript", ".tsx": "typescriptreact", ".mts": "typescript", ".cts": "typescript", ".js": "javascript", ".jsx": "javascriptreact", ".mjs": "javascript", ".cjs": "javascript"},
        "program": "typescript-language-server", "words": ["--stdio"], "install": "npm install -g typescript@5 typescript-language-server",
        # It needs TypeScript's own checker, a file named tsserver.js: the project's own when it has one, so the project
        # is checked by the version it is built with, and otherwise the one installed beside the server. TypeScript 7
        # no longer has that file, which is why the install asks for 5
        "finds": {"typescript": [place + "/typescript/lib/tsserver.js" for place in ("node_modules", "*/node_modules", "{beside}/..", "{beside}/../..", "{beside}/../lib/node_modules", "{beside}/node_modules")]},
        "options": {"tsserver": {"path": "{typescript}"}},
    },
    {"id": "json", "title": "JSON", "files": {".json": "json", ".jsonc": "jsonc"}, "program": "vscode-json-language-server", "words": ["--stdio"], "install": "npm install -g vscode-langservers-extracted"},
    {"id": "css", "title": "CSS", "files": {".css": "css", ".scss": "scss", ".less": "less"}, "program": "vscode-css-language-server", "words": ["--stdio"], "install": "npm install -g vscode-langservers-extracted"},
    {"id": "html", "title": "HTML", "files": {".html": "html", ".htm": "html"}, "program": "vscode-html-language-server", "words": ["--stdio"], "install": "npm install -g vscode-langservers-extracted"},
]

running = {}  # (project id, language id) -> Server
guard = threading.Lock()


class Refused(ValueError):
    pass


def extra():
    """Languages the owner added by a setting."""
    found = []

    for part in os.environ.get(EXTRA, "").split(";"):
        pieces = part.split("=", 2)

        if len(pieces) == 3 and all(piece.strip() for piece in pieces):
            name, endings, command = (piece.strip() for piece in pieces)
            words = command.split()
            found.append({"id": name.lower().replace(" ", "-"), "title": name, "files": {ending.strip(): name.lower() for ending in endings.split(",") if ending.strip().startswith(".")}, "program": words[0], "words": words[1:]})

    return found


def languages():
    return LANGUAGES + extra()


def language_of(path):
    """The language a file is written in, by how its name ends, and what the protocol calls it. None for a file no
    language here claims."""
    ending = Path(path).suffix.lower()

    for language in languages():
        if ending in language["files"]:
            return language, language["files"][ending]

    return None, None


def found(language):
    return outside.where(language["program"])


def address(file):
    return Path(file).resolve().as_uri()


def path_of(uri):
    parts = urlsplit(uri)
    text = unquote(parts.path)

    return Path(text[1:] if os.name == "nt" and text.startswith("/") and ":" in text[:4] else text)


def filled(value, made):
    """A language's settings with each {name} in them put in."""
    if isinstance(value, dict):
        return {key: filled(inner, made) for key, inner in value.items()}

    if isinstance(value, str):
        for name, put in made.items():
            value = value.replace("{" + name + "}", put)

    return value


def located(language, root, program):
    """The files or folders a language needs found for it, each the first of its listed places that is there: in the
    project, or beside the server's own program."""
    beside = Path(program).resolve().parent
    made = {}

    for name, places in (language.get("finds") or {}).items():
        for place in places:
            wanted = place.replace("{beside}", str(beside))
            hits = [Path(wanted)] if Path(wanted).is_absolute() else sorted(root.glob(wanted))
            hit = next((hit.resolve() for hit in hits if hit.exists()), None)

            if hit is not None:
                made[name] = str(hit)
                break

    return made


def without_unfilled(value):
    """Settings with anything left out that still names something that was not found, so a server falls back on its own."""
    if isinstance(value, dict):
        kept = {key: without_unfilled(inner) for key, inner in value.items()}

        return {key: inner for key, inner in kept.items() if inner not in (None, {})}

    return None if isinstance(value, str) and "{" in value and "}" in value else value


class Server:
    """One language server running for one project."""

    def __init__(self, project_path, language, program):
        self.root = Path(project_path).resolve()
        self.language = language
        made = {"python": servers.own_python(self.root, self.root)[1] or "python", **located(language, self.root, program)}
        self.settings = without_unfilled(filled(language.get("settings") or {}, made)) or {}
        self.options = without_unfilled(filled(language.get("options") or {}, made)) or {}
        self.problems = {}  # the address of a file -> what the server last said is wrong with it
        self.open = {}  # the address of a file -> the version of it the server was last sent
        self.waiting = {}  # the number of a question -> where its answer is put
        self.number = 0
        self.lock = threading.Lock()
        self.used = time.monotonic()
        self.ready = threading.Event()
        self.ended = False
        self.changed = 0  # goes up each time what is wrong with any file changes
        launch = terminals.one_command(outside.joined([program, *language["words"]])) if terminals.WINDOWS else [program, *language["words"]]
        self.process = subprocess.Popen(launch, cwd=str(self.root), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=terminals.clean_environment(self.root))
        threading.Thread(target=self.listen, daemon=True, name=f"language-{language['id']}").start()
        threading.Thread(target=self.greet, daemon=True).start()

    # ---- the protocol: each message is JSON with its length said first ----

    def send(self, message):
        body = json.dumps(message).encode("utf-8")

        try:
            with self.lock:
                self.process.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
                self.process.stdin.flush()
        except (OSError, ValueError):
            self.ended = True

    def tell(self, method, params):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def ask(self, method, params, seconds=10):
        with self.lock:
            self.number += 1
            number = self.number

        answer = {"done": threading.Event(), "result": None}
        self.waiting[number] = answer
        self.send({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
        answer["done"].wait(seconds)
        self.waiting.pop(number, None)

        return answer["result"]

    def listen(self):
        stream = self.process.stdout

        try:
            while True:
                length = 0

                while (line := stream.readline()) not in (b"\r\n", b"\n"):
                    if not line:
                        return

                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":", 1)[1])

                try:
                    self.heard(json.loads(stream.read(length)))
                except ValueError:
                    continue
        except (OSError, ValueError):
            pass
        finally:
            self.ended = True
            self.ready.set()

    def heard(self, message):
        method = message.get("method")

        if method is None:  # an answer to something asked
            answer = self.waiting.get(message.get("id"))

            if answer is not None:
                answer["result"] = message.get("result")
                answer["done"].set()

            return

        if method == "textDocument/publishDiagnostics":
            params = message.get("params") or {}
            said = params.get("diagnostics") or []

            if said:
                self.problems[params.get("uri")] = said
            else:
                self.problems.pop(params.get("uri"), None)

            self.changed += 1
        elif "id" in message:  # the server asks something of the editor, and waits for an answer
            if method == "workspace/configuration":
                items = (message.get("params") or {}).get("items") or []
                result = [self.settings.get(item.get("section") or "", {}) for item in items]
            else:
                result = None  # such as being told it may report its progress: agreed to, and nothing more is needed

            self.send({"jsonrpc": "2.0", "id": message["id"], "result": result})

    def greet(self):
        root = self.root.as_uri()
        self.ask("initialize", {
            "processId": os.getpid(), "rootUri": root, "rootPath": str(self.root), "workspaceFolders": [{"uri": root, "name": self.root.name}],
            "capabilities": {
                "textDocument": {"publishDiagnostics": {"relatedInformation": False, "versionSupport": False}, "synchronization": {"didSave": True}},
                "workspace": {"configuration": True, "workspaceFolders": True},
            },
            "initializationOptions": self.options,
        }, START_SECONDS)
        self.tell("initialized", {})
        self.tell("workspace/didChangeConfiguration", {"settings": self.settings})
        self.ready.set()

    # ---- what the editor tells it ----

    def show(self, file, kind, text):
        """Tells the server what a file holds now: opened the first time, changed after that."""
        self.ready.wait(START_SECONDS)
        self.used = time.monotonic()
        uri = address(file)

        if uri in self.open:
            self.open[uri] += 1
            self.tell("textDocument/didChange", {"textDocument": {"uri": uri, "version": self.open[uri]}, "contentChanges": [{"text": text}]})
        else:
            for old in list(self.open)[: max(0, len(self.open) - MOST_OPEN + 1)]:
                self.close(old)

            self.open[uri] = 1
            self.tell("textDocument/didOpen", {"textDocument": {"uri": uri, "languageId": kind, "version": 1, "text": text}})

    def close(self, uri):
        if self.open.pop(uri, None) is not None:
            self.tell("textDocument/didClose", {"textDocument": {"uri": uri}})

    def stop(self):
        self.ended = True

        try:
            self.process.kill()
        except OSError:
            pass


def tidy():
    """Stops the servers nobody has used for a while, and forgets the ones that have ended."""
    with guard:
        for key, server in list(running.items()):
            if server.ended or time.monotonic() - server.used > IDLE_SECONDS:
                running.pop(key)
                server.stop()


def server_for(project, language):
    """The server of a language for a project, started when there is none. None when its program is not on this computer."""
    tidy()
    key = (project.id, language["id"])

    with guard:
        server = running.get(key)

        if server is None:
            program = found(language)

            if program is None:
                return None

            try:
                server = running[key] = Server(project.path, language, program)
            except OSError as error:
                LOG.warning("The %s language server could not be started: %s", language["title"], error)
                return None

        return server


def inside(project, path):
    target = (Path(project.path) / path).resolve()

    if not target.is_relative_to(Path(project.path).resolve()):
        raise Refused("That file is not in the project.")

    return target


def show(project, path, text):
    """The editor shows a file, or its text has changed. Says which language it is and whether that language's server
    is on this computer."""
    target = inside(project, path)
    language, kind = language_of(path)

    if language is None:
        return {"language": None, "installed": False}

    if len(text) > MOST_TEXT:
        return {"language": language["id"], "installed": bool(found(language)), "too_large": True}

    server = server_for(project, language)

    if server is not None:
        server.show(target, kind, text)

    return {"language": language["id"], "installed": server is not None}


def close(project, path):
    target = inside(project, path)
    language, _ = language_of(path)
    server = running.get((project.id, language["id"])) if language else None

    if server is not None:
        server.close(address(target))


def problems(project):
    """Everything the project's servers say is wrong, worst first within each file, with where and why."""
    root = Path(project.path).resolve()
    listed = []

    for (project_id, _), server in list(running.items()):
        if project_id != project.id:
            continue

        server.used = time.monotonic()

        for uri, said in list(server.problems.items()):
            try:
                path = path_of(uri).resolve().relative_to(root).as_posix()
            except (ValueError, OSError):
                continue  # about a file outside the project, such as one of a package's own

            for item in said:
                start, end = (item.get("range") or {}).get("start") or {}, (item.get("range") or {}).get("end") or {}
                code = item.get("code")

                listed.append({
                    "path": path, "line": int(start.get("line", 0)) + 1, "column": int(start.get("character", 0)) + 1,
                    "end_line": int(end.get("line", start.get("line", 0))) + 1, "end_column": int(end.get("character", start.get("character", 0))) + 1,
                    "kind": KINDS.get(item.get("severity"), "error"), "message": str(item.get("message") or "")[:2000],
                    "source": str(item.get("source") or server.language["title"]), "code": str(code.get("value") if isinstance(code, dict) else code or ""),
                })

    order = {"error": 0, "warning": 1, "info": 2, "hint": 3}
    listed.sort(key=lambda item: (item["path"], order[item["kind"]], item["line"], item["column"]))

    return listed[:MOST_PROBLEMS]


def shown_languages(project):
    return [
        {"id": language["id"], "title": language["title"], "endings": sorted(language["files"]), "installed": bool(found(language)), "running": (project.id, language["id"]) in running, "install": language.get("install") or ""}
        for language in languages()
    ]


def install(project, language_id, cols=80, rows=24):
    language = next((item for item in languages() if item["id"] == language_id), None)

    if language is None or not language.get("install"):
        raise Refused("There is no install command for that language. Install its server the way its maker says.")

    try:
        return terminals.start(project, cols=cols, rows=rows, run=language["install"], name=f"Install {language['title']}")
    except terminals.Refused as error:
        raise Refused(str(error))


def stop_all(project_id=None):
    with guard:
        for key in [key for key in running if project_id is None or key[0] == project_id]:
            running.pop(key).stop()
