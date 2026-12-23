"""Tool servers the user connects, speaking the Model Context Protocol. A server is a program the user names, such as
their hosting company's, started on this machine and spoken to over its input and output. Its tools are offered to
every agent beside the built-in ones, whatever model the agent runs on, and every call goes through the same approval
cards as any other tool. Nothing here knows which server it is talking to."""
import atexit
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import threading

from sqlalchemy import select

from app.runtime import vault
from app.runtime.types import Tool

LOG = logging.getLogger("uvicorn.error")
PROTOCOL = "2025-06-18"
START_SECONDS = 45
CALL_SECONDS = 180
NAME = re.compile(r"[a-z][a-z0-9_]{0,23}")
MOST_SERVERS = 8
MOST_TOOLS = 80  # from one server. A server with hundreds of tools would crowd out everything else the agent is told
SCHEMA_CHARS = 2500
DESCRIPTION_CHARS = 1200
SERVERS = {}  # the servers this process has started, by what they were started with
OPENING = threading.Lock()
KINDS = {}  # how careful to be with each tool offered, by the name agents call it by
DESTROYS = r"destruct|delete|remove|destroy|drop|wipe|reset|restore|recreate|reinstall|purge"
LOOKS = r"(^|[-_./])(search|read|list|get|describe|status|show|find)($|[-_./])"


def table():
    from app.persistence.models import McpServer  # imported late: the models import the runtime

    return McpServer


class Refused(Exception):
    """A server could not be started, did not answer, or answered with an error."""


class Server:
    """One running tool server. Requests are numbered, and a thread reads the answers back to whoever is waiting."""

    def __init__(self, command, env):
        self.command, self.env = command, env
        self.process = None
        self.waiting = {}
        self.lock = threading.Lock()
        self.count = 0
        self.tools = None

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def start(self):
        try:
            self.process = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**os.environ, **self.env},
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
        except OSError as error:
            raise Refused(f"it could not be started: {error}")

        threading.Thread(target=self.read, daemon=True).start()
        self.ask("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "ai-agent-service", "version": "1"}}, START_SECONDS)
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def read(self):
        process = self.process

        for line in process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue  # a server that prints something else on its output is ignored, not fatal

            if not isinstance(message, dict):
                continue

            if "method" in message and "id" in message:  # the server asking something of us: only a ping is answered
                answer = {"result": {}} if message["method"] == "ping" else {"error": {"code": -32601, "message": "Not supported"}}
                self.send({"jsonrpc": "2.0", "id": message["id"], **answer})
            elif message.get("id") in self.waiting:
                slot = self.waiting[message["id"]]
                slot["answer"] = message
                slot["done"].set()

        for slot in list(self.waiting.values()):  # it has gone: nobody is left waiting for an answer that will not come
            slot["done"].set()

    def send(self, message):
        try:
            with self.lock:
                self.process.stdin.write(json.dumps(message) + "\n")
                self.process.stdin.flush()
        except (OSError, ValueError) as error:
            raise Refused(f"it has stopped: {error}")

    def ask(self, method, params, seconds):
        with self.lock:
            self.count += 1
            number = self.count

        slot = self.waiting[number] = {"done": threading.Event(), "answer": None}

        try:
            self.send({"jsonrpc": "2.0", "id": number, "method": method, "params": params})

            if not slot["done"].wait(seconds):
                raise Refused(f"it did not answer within {seconds} seconds")
        finally:
            self.waiting.pop(number, None)

        answer = slot["answer"]

        if answer is None:
            raise Refused("it stopped before it answered")

        if "error" in answer:
            raise Refused(str((answer["error"] or {}).get("message") or answer["error"])[:500])

        return answer.get("result") or {}

    def listed(self):
        if self.tools is None:
            found, cursor = [], None

            while True:
                page = self.ask("tools/list", {"cursor": cursor} if cursor else {}, START_SECONDS)
                found += page.get("tools") or []
                cursor = page.get("nextCursor")

                if not cursor or len(found) > 2000:
                    break

            self.tools = found

        return self.tools

    def call(self, name, arguments):
        result = self.ask("tools/call", {"name": name, "arguments": arguments}, CALL_SECONDS)
        parts = [part.get("text") or "" if part.get("type") == "text" else f"[{part.get('type', 'something')} not shown]" for part in result.get("content") or [] if isinstance(part, dict)]
        text = "\n".join(part for part in parts if part).strip() or (json.dumps(result["structuredContent"]) if result.get("structuredContent") else "(no output)")

        return f"Error: {text}" if result.get("isError") else text

    def stop(self):
        if self.alive():
            self.process.terminate()


def words(command):
    """A command line as the list of words to start, with the program found on this machine. On Windows a program
    installed by npm is a .cmd file, which has to be run through the command interpreter."""
    parts = shlex.split(command, posix=os.name != "nt")

    if not parts:
        raise Refused("give the command that starts the server")

    found = shutil.which(parts[0])

    if found is None:
        raise Refused(f"{parts[0]} was not found on this machine. Install it first, then try again.")

    return ["cmd.exe", "/c", found, *parts[1:]] if found.lower().endswith((".cmd", ".bat")) else [found, *parts[1:]]


def running(row, secrets):
    """The live server for a saved one, started if it is not running. One is kept per set of settings, for as long as
    this process lives."""
    missing = [name for name in row.secrets or [] if not secrets.get(name)]

    if missing:
        raise Refused(f"it needs the secret{'s' if len(missing) != 1 else ''} {', '.join(missing)}, which {'are' if len(missing) != 1 else 'is'} not saved under Secrets")

    env = {name: secrets[name] for name in row.secrets or []}
    key = (row.owner_id, row.name, row.command, hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest())

    with OPENING:
        server = SERVERS.get(key)

        if server is None or not server.alive():
            for old in [old for old in SERVERS if old[:2] == key[:2]]:  # its settings changed: the old one is no use
                SERVERS.pop(old).stop()

            server = Server(words(row.command), env)
            server.start()
            SERVERS[key] = server

        return server


def kind_of(tool):
    """How careful to be with a tool, from what its server says of it and from its name: 'read' only looks, 'destroy'
    can remove or overwrite something, and anything else changes things in the ordinary way."""
    notes = tool.get("annotations") or {}
    name = str(tool.get("name") or "").lower()

    if notes.get("destructiveHint") is True or re.search(DESTROYS, name):
        return "destroy"

    if notes.get("readOnlyHint") is True or re.search(LOOKS, name):
        return "read"

    return "change"


def named(given):
    """The operations a call names: the short single words given at its top level, and in each item of a list of calls.
    What an operation is handed (its own parameters, one level further in) is never read as a name."""
    found = []

    for value in given.values() if isinstance(given, dict) else []:
        if isinstance(value, str) and 0 < len(value) <= 120 and not re.search(r"\s", value):
            found.append(value.lower())
        elif isinstance(value, list):
            found += [word for item in value if isinstance(item, dict) for word in named({key: inner for key, inner in item.items() if isinstance(inner, str)})]

    return found


def careful(name, arguments):
    """How careful to be with one call. Some servers put everything behind one tool that is told which operation to run:
    then the operation named decides, so looking something up is not asked about and removing something always is.
    A call that cannot be read is treated as the tool itself is."""
    kind = KINDS.get(name)

    if kind != "change":
        return kind

    try:
        given = json.loads((arguments or {}).get("arguments") or "{}")
    except (ValueError, AttributeError):
        return kind

    operations = named(given)

    if any(re.search(DESTROYS, operation) for operation in operations):
        return "destroy"

    if operations and all(re.search(LOOKS, operation) for operation in operations):
        return "read"

    return kind


def offered(row, server):
    """A server's tools as the agent is given them. Every one takes its arguments as a single piece of JSON text, with
    the server's own description of them in words: that shape is accepted by every model, where a server's own shapes are not."""
    made, label = [], row.name

    for tool in server.listed()[:MOST_TOOLS]:
        theirs = str(tool.get("name") or "")
        name = re.sub(r"[^a-zA-Z0-9_]", "_", f"{label}_{theirs}")[:64]
        kind = kind_of(tool)
        shape = json.dumps(tool.get("inputSchema") or {}, separators=(",", ":"))[:SCHEMA_CHARS]

        KINDS[name] = kind

        def call(arguments, server=server, theirs=theirs, label=label):
            try:
                given = json.loads(arguments) if (arguments or "").strip() else {}
            except ValueError as error:
                raise ValueError(f"arguments must be a JSON object in text: {error}")

            if not isinstance(given, dict):
                raise ValueError("arguments must be a JSON object in text, such as {\"query\": \"vps snapshot\"}")

            try:
                return server.call(theirs, given)
            except Refused as error:
                raise ValueError(f"The {label} server did not do it: {error}")

        made.append(Tool(
            name=name,
            description=(
                f"From the user's {label} server. {str(tool.get('description') or theirs)[:DESCRIPTION_CHARS]}\n"
                + ("This one can destroy or overwrite something: the user is asked every time. " if kind == "destroy" else "")
                + f"Its arguments, as JSON Schema: {shape}"
            ),
            parameters={
                "type": "object",
                "properties": {"arguments": {"type": "string", "description": "The arguments as one JSON object, written as text. {} when it takes none."}},
                "required": ["arguments"],
                "additionalProperties": False,
            },
            function=call,
            timeout=CALL_SECONDS + 15,
            needs_approval=False if kind == "read" else (lambda arguments, name=name: careful(name, arguments) != "read"),
            permission="run_command",
        ))

    return made


def tools(session, owner_id):
    """Every tool of every server the owner has connected. A server that will not start is left out and noted in the
    log: one broken server must never stop a chat. Blocking, so call it from a thread."""
    owned = table().owner_id.is_(None) if owner_id is None else table().owner_id == owner_id
    rows = session.scalars(select(table()).where(owned).order_by(table().name)).all()

    if not rows:
        return []

    secrets, made = vault.load(session, owner_id), []

    for row in rows:
        try:
            made += offered(row, running(row, secrets))
        except Refused as error:
            LOG.warning("The %s tool server is not available: %s", row.name, error)

    return made


def checked(session, owner_id, row):
    """Starts a server and says what it offers, for the settings page. Raises Refused with the reason when it cannot."""
    server = running(row, vault.load(session, owner_id))

    return [{"name": str(tool.get("name")), "kind": kind_of(tool)} for tool in server.listed()]


def saved(session, owner_id):
    owned = table().owner_id.is_(None) if owner_id is None else table().owner_id == owner_id

    return [{"name": row.name, "command": row.command, "secrets": list(row.secrets or [])} for row in session.scalars(select(table()).where(owned).order_by(table().name)).all()]


def find(session, owner_id, name):
    owned = table().owner_id.is_(None) if owner_id is None else table().owner_id == owner_id

    return session.scalar(select(table()).where(owned, table().name == name))


def save(session, owner_id, name, command, secrets):
    name, command = (name or "").strip().lower(), " ".join((command or "").split())
    secrets = [secret.strip() for secret in secrets or [] if secret.strip()]

    if not NAME.fullmatch(name):
        raise ValueError("Name the server in small letters, digits and underscores, starting with a letter, such as hostinger.")

    if not command or len(command) > 500:
        raise ValueError("Give the command that starts the server, such as: hostinger-vps-mcp")

    if any(not vault.NAME.fullmatch(secret) for secret in secrets) or len(secrets) > 10:
        raise ValueError("List the secrets it needs by their names, such as HOSTINGER_API_TOKEN.")

    row = find(session, owner_id, name)

    if row is None:
        if len(saved(session, owner_id)) >= MOST_SERVERS:
            raise ValueError(f"There can be at most {MOST_SERVERS} servers.")

        row = table()(owner_id=owner_id, name=name)
        session.add(row)

    row.command, row.secrets = command, secrets
    session.commit()

    return row


def remove(session, owner_id, name):
    row = find(session, owner_id, name)

    if row is None:
        return False

    for key in [key for key in SERVERS if key[:2] == (owner_id, name)]:
        SERVERS.pop(key).stop()

    session.delete(row)
    session.commit()

    return True


@atexit.register
def stop_all():
    for server in SERVERS.values():
        server.stop()
