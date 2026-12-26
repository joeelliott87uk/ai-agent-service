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
        # {type_checking} is the owner's choice in the Code settings. Whatever it is, a name that does not exist is an error
        "settings": {"python": {"pythonPath": "{python}"}, "python.analysis": {"diagnosticMode": "workspace", "autoSearchPaths": True, "useLibraryCodeForTypes": True, "typeCheckingMode": "{type_checking}", "diagnosticSeverityOverrides": {"reportUndefinedVariable": "error"}}},
    },
    # A second server for the same files: this one formats Python, lints it, and offers the fix for what it finds
    {"id": "ruff", "title": "Ruff (formats and lints Python)", "files": {".py": "python", ".pyi": "python"}, "program": "ruff", "words": ["server"], "install": "python -m pip install ruff"},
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
chosen = {"type_checking": "off"}  # the owner's choices that a language server is told, from the Code settings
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


def languages_of(path):
    """Every language entry that claims a file, each with what the protocol calls the file. More than one can: one
    server may understand a language and another format it."""
    ending = Path(path).suffix.lower()

    return [(language, language["files"][ending]) for language in languages() if ending in language["files"]]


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


def section_of(settings, name):
    """The settings under one name, as a server is answered when it asks for them. Settings kept under a longer name
    ("python.analysis") are also part of the shorter one ("python"), inside it: some servers ask for the short name and
    look inside, and some ask for the long one."""
    found = dict(settings.get(name) or {})

    for longer, inner in settings.items():
        if name and longer.startswith(name + "."):
            place = found

            for part in longer[len(name) + 1:].split(".")[:-1]:
                place = place.setdefault(part, {})

            place[longer.rsplit(".", 1)[-1]] = inner

    return found


class Server:
    """One language server running for one project."""

    def __init__(self, project_path, language, program):
        self.root = Path(project_path).resolve()
        self.language = language
        self.made = {"python": servers.own_python(self.root, self.root)[1] or "python", **located(language, self.root, program)}
        self.settings = without_unfilled(filled(language.get("settings") or {}, {**self.made, **chosen})) or {}
        self.options = without_unfilled(filled(language.get("options") or {}, {**self.made, **chosen})) or {}
        self.problems = {}  # the address of a file -> what the server last said is wrong with it
        self.open = {}  # the address of a file -> the version of it the server was last sent
        self.waiting = {}  # the number of a question -> where its answer is put
        self.number = 0
        self.lock = threading.Lock()
        self.used = time.monotonic()
        self.ready = threading.Event()
        self.ended = False
        self.changed = 0  # goes up each time what is wrong with any file changes
        self.can = {}  # what this server said it can do, when it was greeted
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
                result = [section_of(self.settings, item.get("section") or "") for item in items]
            else:
                result = None  # such as being told it may report its progress: agreed to, and nothing more is needed

            self.send({"jsonrpc": "2.0", "id": message["id"], "result": result})

    def greet(self):
        root = self.root.as_uri()
        greeted = self.ask("initialize", {
            "processId": os.getpid(), "rootUri": root, "rootPath": str(self.root), "workspaceFolders": [{"uri": root, "name": self.root.name}],
            "capabilities": {
                "textDocument": {
                    "publishDiagnostics": {"relatedInformation": False, "versionSupport": False}, "synchronization": {"didSave": True},
                    "hover": {"contentFormat": ["markdown", "plaintext"]}, "definition": {"linkSupport": False}, "references": {}, "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                    "completion": {"completionItem": {"snippetSupport": False, "documentationFormat": ["markdown", "plaintext"]}, "contextSupport": True},
                    "signatureHelp": {"signatureInformation": {"documentationFormat": ["markdown", "plaintext"], "parameterInformation": {"labelOffsetSupport": True}}},
                    "rename": {"prepareSupport": False}, "formatting": {},
                    "codeAction": {"codeActionLiteralSupport": {"codeActionKind": {"valueSet": ["quickfix", "refactor", "source", "source.organizeImports", "source.fixAll"]}}},
                },
                "workspace": {"configuration": True, "workspaceFolders": True, "workspaceEdit": {"documentChanges": True}},
            },
            "initializationOptions": self.options,
        }, START_SECONDS)
        self.can = (greeted or {}).get("capabilities") or {}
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


def choose(values):
    """Takes the owner's Code settings, and tells every language server that is running the ones it goes by, so a
    change shows at once. Returns the settings as they were given."""
    wanted = {name: values[name] for name in chosen if name in values}

    if wanted != chosen:
        chosen.update(wanted)

        with guard:
            now = list(running.values())

        for server in now:
            settings = without_unfilled(filled(server.language.get("settings") or {}, {**server.made, **chosen})) or {}

            if settings != server.settings:
                server.settings = settings

                try:
                    server.tell("workspace/didChangeConfiguration", {"settings": settings})
                except (OSError, ValueError):
                    pass

    return values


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
    """The editor shows a file, or its text has changed. Says which language it is, whether a server for it is on this
    computer, and which of the servers that would look at it are not."""
    target = inside(project, path)
    claimed = languages_of(path)

    if not claimed:
        return {"language": None, "installed": False, "missing": []}

    if len(text) > MOST_TEXT:
        return {"language": claimed[0][0]["id"], "installed": bool(found(claimed[0][0])), "missing": [], "too_large": True}

    missing = []

    for language, kind in claimed:
        server = server_for(project, language)

        if server is None:
            missing.append(language["id"])
        else:
            server.show(target, kind, text)

    return {"language": claimed[0][0]["id"], "installed": len(missing) < len(claimed), "missing": missing}


def close(project, path):
    target = inside(project, path)

    for language, _ in languages_of(path):
        server = running.get((project.id, language["id"]))

        if server is not None:
            server.close(address(target))


# ---- questions the editor asks about a place in a file ----

# Each thing that can be asked, and what a server says it can do when it can answer it
ASKED = {
    "textDocument/hover": "hoverProvider", "textDocument/definition": "definitionProvider", "textDocument/references": "referencesProvider",
    "textDocument/documentSymbol": "documentSymbolProvider", "textDocument/completion": "completionProvider", "textDocument/signatureHelp": "signatureHelpProvider",
    "textDocument/rename": "renameProvider", "textDocument/formatting": "documentFormattingProvider", "textDocument/codeAction": "codeActionProvider",
}
ASK_SECONDS = 8


def with_paths(value, root):
    """An answer with every address in it also given as a path in the project, which is how the page names a file. An
    address outside the project gets no path. A set of changes to files is also given as one list, file by file,
    whichever of the two shapes the server sent it in."""
    def path_for(uri):
        try:
            return path_of(uri).resolve().relative_to(root).as_posix()
        except (ValueError, OSError):
            return None

    if isinstance(value, list):
        return [with_paths(item, root) for item in value]

    if not isinstance(value, dict):
        return value

    made = {key: with_paths(inner, root) for key, inner in value.items() if key != "changes"}

    for key in ("uri", "targetUri"):
        if isinstance(value.get(key), str):
            made["path"] = path_for(value[key])

    if isinstance(value.get("changes"), dict) or isinstance(value.get("documentChanges"), list):
        files = [{"path": path_for(uri), "edits": edits} for uri, edits in (value.get("changes") or {}).items()]
        files += [{"path": path_for((item.get("textDocument") or {}).get("uri") or ""), "edits": item.get("edits") or []} for item in value.get("documentChanges") or [] if isinstance(item, dict) and "textDocument" in item]
        made["files"] = [item for item in files if item["path"]]

    return made


def ask(project, path, method, params):
    """Asks the servers that look at a file something about it, and gives back what they say. Lists from several
    servers are joined, and for anything else the first answer stands."""
    if method not in ASKED:
        raise Refused("That is not something that can be asked.")

    target = inside(project, path)
    root = Path(project.path).resolve()
    answers = []

    for language, _ in languages_of(path):
        server = running.get((project.id, language["id"]))

        if server is None or server.ended or not server.can.get(ASKED[method]) or address(target) not in server.open:
            continue

        server.used = time.monotonic()
        said = server.ask(method, {**(params or {}), "textDocument": {"uri": address(target)}}, ASK_SECONDS)

        if said is not None:
            answers.append(with_paths(said, root))

    if not answers:
        return None

    if all(isinstance(said, list) for said in answers):
        return [item for said in answers for item in said]

    return answers[0]


def place(text, position):
    """Where in a text a line and character are, as the protocol counts them."""
    lines = text.split("\n")
    line = min(int(position.get("line", 0)), len(lines))

    return sum(len(before) + 1 for before in lines[:line]) + min(int(position.get("character", 0)), len(lines[line]) if line < len(lines) else 0)


def changed(text, edits):
    """A text with a server's edits made to it, the last in the file first so the places of the others stay true."""
    spans = sorted(((place(text, (edit.get("range") or {}).get("start") or {}), place(text, (edit.get("range") or {}).get("end") or {}), str(edit.get("newText") or "")) for edit in edits), reverse=True)

    for start, end, new in spans:
        text = text[:start] + new + text[end:]

    return text


def apply(project, files):
    """Makes a set of changes to files on disk: a rename across the project, or a fix that reaches into other files.
    Every file is checked first, so either all of it is done or none: a file outside the project or one the owner has
    locked stops the whole of it."""
    from app.runtime import locks

    ready = []

    for item in files:
        target = inside(project, item["path"])

        try:
            locks.check(project.path, str(target))
        except locks.Locked as error:
            raise Refused(str(error))

        try:
            before = target.read_bytes().decode("utf-8")  # as bytes, so the line endings it has are seen and kept
        except (OSError, UnicodeDecodeError):
            raise Refused(f"{item['path']} could not be read, so nothing was changed.")

        ready.append((target, changed(before.replace("\r\n", "\n"), item.get("edits") or []), "\r\n" in before))

    for target, after, windows_lines in ready:
        target.write_text(after.replace("\n", "\r\n") if windows_lines else after, encoding="utf-8", newline="")

    return [item["path"] for item in files]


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


# ---- the same understanding, for agents ----

SETTLE_SECONDS = 6  # how long a server is given to say what is wrong with a file it has just been shown
AGENT_NOTE = (
    "This project is checked by language servers, the same ones that underline errors in the user's editor. "
    "Before you say a piece of work is done, call code_problems on each file you changed and fix every error it reports that your change caused. "
    "Use find_definition and find_uses to see how a name is used across the project before you change it, and rename_symbol to rename one everywhere at once."
)


def checked_now(project, path):
    """Has the servers look at a file as it is on disk, and waits for what they say about it to settle."""
    target = inside(project, path)

    try:
        text = target.read_bytes().decode("utf-8").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError):
        raise Refused(f"{path} could not be read.")

    said = show(project, path, text)
    mine = [server for (project_id, _), server in list(running.items()) if project_id == project.id]
    seen, until = None, time.monotonic() + SETTLE_SECONDS

    while time.monotonic() < until:  # until nothing new has been said for a moment
        now = sum(server.changed for server in mine)

        if now == seen and now > 0:
            break

        seen = now
        time.sleep(0.6)

    return said


def told(found, most=60):
    lines = [f"{item['path']}:{item['line']}:{item['column']} {item['kind']}: {item['message']}" + (f" ({item['source']} {item['code']})".rstrip() if item["source"] else "") for item in found[:most]]

    return "\n".join(lines) + (f"\nand {len(found) - most} more." if len(found) > most else "")


def position_of(project, path, line, name):
    """Where a name is on a line of a file, as the servers count it. An agent knows the line and the name, not the column."""
    target = inside(project, path)

    try:
        lines = target.read_bytes().decode("utf-8").replace("\r\n", "\n").split("\n")
    except (OSError, UnicodeDecodeError):
        raise Refused(f"{path} could not be read.")

    if not 1 <= int(line) <= len(lines) or name not in lines[int(line) - 1]:
        raise Refused(f"{name} is not on line {line} of {path}. Read the file again and give the line it is on.")

    return {"line": int(line) - 1, "character": lines[int(line) - 1].index(name) + min(1, len(name) - 1)}


def line_at(project, path, line):
    try:
        return inside(project, path).read_bytes().decode("utf-8", "replace").replace("\r\n", "\n").split("\n")[line].strip()[:160]
    except (OSError, IndexError):
        return ""


def agent_tools(engine, project_id):
    """What an agent can ask of the language servers in a project. Each works for whatever languages have a server here,
    and says so plainly when a file's language has none."""
    from sqlalchemy.orm import Session

    from app.persistence.models import Project
    from app.runtime.types import Tool

    def project():
        with Session(engine) as own:
            found = own.get(Project, project_id)

            if found is None:
                raise Refused("The project is no longer open.")

            own.expunge(found)

            return found

    def unchecked(said, path):
        if said["language"] is None:
            return f"No language server here understands {path}, so it cannot be checked this way."

        return f"{path} is not being checked: the language server for it is not installed on this computer. Tell the user they can install it from the Problems tab." if not said["installed"] else ""

    def code_problems(path=None):
        try:
            mine = project()

            if not path:
                found = problems(mine)

                return told(found) if found else "No problems are known in the project. Only files that have been opened or checked are known about: give a path to check one."

            said = checked_now(mine, path)
            found = [item for item in problems(mine) if item["path"] == Path(path).as_posix().lstrip("./")]

            return unchecked(said, path) or (told(found) if found else f"No problems found in {path}.")
        except Refused as error:
            return f"Error: {error}"

    def places(path, line, name, method, extra=None):
        mine = project()
        said = checked_now(mine, path)

        if unchecked(said, path):
            return None, unchecked(said, path)

        answer = ask(mine, path, method, {"position": position_of(mine, path, line, name), **(extra or {})})
        found = [item for item in (answer if isinstance(answer, list) else [answer] if answer else []) if isinstance(item, dict) and item.get("path")]

        return (mine, found), ""

    def find_definition(path, line, name):
        try:
            got, why = places(path, line, name, "textDocument/definition")

            if got is None:
                return why

            mine, found = got
            spans = [(item["path"], ((item.get("targetSelectionRange") or item.get("range") or {}).get("start") or {}).get("line", 0)) for item in found]

            return "\n".join(f"{where}:{at + 1}  {line_at(mine, where, at)}" for where, at in spans) or f"{name} is not defined in this project. It may come from a package."
        except Refused as error:
            return f"Error: {error}"

    def find_uses(path, line, name):
        try:
            got, why = places(path, line, name, "textDocument/references", {"context": {"includeDeclaration": True}})

            if got is None:
                return why

            mine, found = got
            spans = sorted({(item["path"], ((item.get("range") or {}).get("start") or {}).get("line", 0)) for item in found})

            return "\n".join(f"{where}:{at + 1}  {line_at(mine, where, at)}" for where, at in spans[:200]) or f"No uses of {name} were found."
        except Refused as error:
            return f"Error: {error}"

    def rename_symbol(path, line, name, new_name):
        try:
            mine = project()
            said = checked_now(mine, path)

            if unchecked(said, path):
                return unchecked(said, path)

            answer = ask(mine, path, "textDocument/rename", {"position": position_of(mine, path, line, name), "newName": new_name})
            files = (answer or {}).get("files") or []

            if not files:
                return f"Error: {name} cannot be renamed here."

            done = apply(mine, files)

            return f"Renamed {name} to {new_name} in {len(done)} file{'' if len(done) == 1 else 's'}: {', '.join(done)}."
        except Refused as error:
            return f"Error: {error}"

    text = {"type": "string"}
    where = {"path": {**text, "description": "The file, as a path inside the project."}, "line": {"type": "integer", "description": "The line the name is on, counted from 1."}, "name": {**text, "description": "The name itself, exactly as it is written on that line."}}

    return [
        Tool(name="code_problems", description="What the language servers say is wrong: the errors and warnings the user sees underlined in their editor. Give a path to check that file as it is on disk now, or no path for everything known in the project. Call it on each file you change before you say the work is done.", parameters={"type": "object", "properties": {"path": {**text, "description": "A file to check, as a path inside the project. Leave it out for the whole project."}}}, function=code_problems, permission="read_file", timeout=60),
        Tool(name="find_definition", description="Where a name is defined: the file and line, found by the language server and not by searching text, so it is the right one of several with the same name.", parameters={"type": "object", "properties": where, "required": ["path", "line", "name"]}, function=find_definition, permission="read_file", timeout=60),
        Tool(name="find_uses", description="Every place in the project a name is used, found by the language server and not by searching text. Use it before changing or removing something, to see what depends on it.", parameters={"type": "object", "properties": where, "required": ["path", "line", "name"]}, function=find_uses, permission="read_file", timeout=60),
        Tool(name="rename_symbol", description="Rename a function, class, variable or other name everywhere it is used in the project, in one go and without touching other things that happen to be spelt the same.", parameters={"type": "object", "properties": {**where, "new_name": {**text, "description": "What to call it."}}, "required": ["path", "line", "name", "new_name"]}, function=rename_symbol, permission="write_file", timeout=60),
    ]


def in_use(project):
    """Whether any language here has its server on this computer, which is when an agent is told to use them."""
    return any(found(language) for language in languages())
