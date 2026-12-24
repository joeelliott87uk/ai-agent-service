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
import time
import urllib.parse

from sqlalchemy import select

from app.runtime import mcp_remote, vault
from app.runtime.mcp_remote import NeedsSignIn, Refused  # one kind of no for both kinds of server
from app.runtime.types import Tool

LOG = logging.getLogger("uvicorn.error")
PROTOCOL = "2025-06-18"
START_SECONDS = 45
CALL_SECONDS = 180
NAME = re.compile(r"[a-z][a-z0-9_]{0,23}")
MOST_SERVERS = 16
MOST_OFFERED = 80  # the most tools from connected servers given to an agent at once. Models refuse a request with too many, and an agent has its own as well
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


REMOTES = {}  # the servers at an address this process is speaking to, by whose they are and their name
CATALOG = (  # services known to run a tool server of their own, to connect with one press. Any other is added by its address
    {"name": "hostinger", "title": "Hostinger", "url": "https://mcp.hostinger.com", "about": "Hosting, domains, DNS and servers."},
    {"name": "github", "title": "GitHub", "url": "https://api.githubcopilot.com/mcp/", "about": "Repositories, issues and pull requests.", "key_at": "https://github.com/settings/personal-access-tokens",
     "key_note": "The key decides what your agents can do. To let them make new repositories, give it access to All repositories and set Administration to Read and write. To let them push code, set Contents to Read and write as well."},
    {"name": "cloudflare", "title": "Cloudflare", "url": "https://mcp.cloudflare.com/mcp", "about": "Workers, storage, DNS and the rest of an account."},
    {"name": "stripe", "title": "Stripe", "url": "https://mcp.stripe.com", "about": "Payments, customers and invoices."},
    {"name": "notion", "title": "Notion", "url": "https://mcp.notion.com/mcp", "about": "Pages and databases."},
    {"name": "linear", "title": "Linear", "url": "https://mcp.linear.app/mcp", "about": "Issues and projects."},
    {"name": "sentry", "title": "Sentry", "url": "https://mcp.sentry.dev/mcp", "about": "Errors and performance of running apps."},
    {"name": "supabase", "title": "Supabase", "url": "https://mcp.supabase.com/mcp", "about": "Databases, sign-in and storage."},
    {"name": "vercel", "title": "Vercel", "url": "https://mcp.vercel.com", "about": "Deployments and projects."},
)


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


def keep_auth(owner_id, name, auth):
    """Saves what a sign-in or a renewal left for a server, in a session of its own: a key is renewed in the middle of
    whatever was using it."""
    from app.persistence.database import SessionLocal  # imported late: the database is not there when this file is first read

    with SessionLocal() as own:
        row = find(own, owner_id, name)

        if row is not None:
            row.auth = auth
            own.commit()


class Signed(mcp_remote.Remote):
    """A server at an address that the owner has signed in to. Its key is renewed just before it runs out, and once more
    if the server says it is no longer good, and the new one is kept. A key the owner pasted is used as it is."""

    def __init__(self, row, secrets, client=None):
        self.owner_id, self.name, self.auth = row.owner_id, row.name, dict(row.auth or {})
        self.pasted = secrets.get((row.secrets or [None])[0]) if row.secrets else None
        super().__init__(row.url, self.current_key, client)

    def renew(self):
        self.auth = mcp_remote.renewed(self.auth)
        keep_auth(self.owner_id, self.name, self.auth)

    def current_key(self):
        if self.pasted:
            return self.pasted

        if self.auth.get("expires_at") and self.auth["expires_at"] - time.time() < mcp_remote.RENEW_BEFORE and self.auth.get("refresh_token"):
            self.renew()

        return self.auth.get("access_token")

    def post(self, message, seconds):
        try:
            return super().post(message, seconds)
        except NeedsSignIn:
            if self.pasted or not self.auth.get("refresh_token"):
                raise

            self.renew()  # raises the same again when it cannot be renewed

            return super().post(message, seconds)


def remote(row, secrets):
    """The server at an address for a saved one. One is kept for each, for as long as its settings stay the same."""
    key = (row.owner_id, row.name)
    settings = (row.url, tuple(row.secrets or []), hashlib.sha256(json.dumps([secrets.get(name) for name in row.secrets or []]).encode()).hexdigest(), (row.auth or {}).get("access_token"))

    with OPENING:
        kept = REMOTES.get(key)

        if kept is None or kept[0] != settings:
            if kept is not None:
                kept[1].stop()

            kept = REMOTES[key] = (settings, Signed(row, secrets))

        return kept[1]


def running(row, secrets):
    """The live server for a saved one, started if it is not running. One is kept per set of settings, for as long as
    this process lives."""
    if row.url:
        return remote(row, secrets)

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
    made, label, used = [], row.name, set()

    for tool in server.listed()[:MOST_TOOLS]:
        if not isinstance(tool, dict) or not tool.get("name"):
            continue  # not a tool as the protocol describes one

        theirs = str(tool["name"])
        name = re.sub(r"[^a-zA-Z0-9_]", "_", f"{label}_{theirs}")

        if len(name) > 64 or name in used:  # a model takes names up to this long, and no two the same: a long one is cut and told apart by a few letters made from the whole of it
            name = f"{name[:57]}_{hashlib.sha256(f'{label}/{theirs}'.encode()).hexdigest()[:6]}"

        used.add(name)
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
        if row.enabled is False:
            continue  # connected, and kept out of the agents' way

        try:
            made += offered(row, running(row, secrets))
        except Refused as error:
            LOG.warning("The %s tool server is not available: %s", row.name, error)
        except Exception:  # whatever a server sends back, it is left out and the chat goes on without it
            LOG.exception("The %s tool server could not be used", row.name)

    if len(made) > MOST_OFFERED:  # a model takes only so many tools in one request, and the agent's own come first
        LOG.warning("%d tools are connected, and only the first %d are offered. Turn a server off in the MCP library to choose which.", len(made), MOST_OFFERED)

    return made[:MOST_OFFERED]


def checked(session, owner_id, row):
    """Starts a server and says what it offers, for the settings page. Raises Refused with the reason when it cannot."""
    server = running(row, vault.load(session, owner_id))

    return [{"name": str(tool.get("name")), "kind": kind_of(tool)} for tool in server.listed()]


def shown(row):
    """What may be shown of a server: never a key, or anything a sign-in left."""
    return {
        "name": row.name, "command": row.command, "secrets": list(row.secrets or []), "url": row.url, "enabled": row.enabled is not False,
        "signed_in": bool((row.auth or {}).get("access_token")) if row.url else None,
        **({"key_at": key_at(row.url), "key_note": key_note(row.url)} if row.url and (key_at(row.url) or key_note(row.url)) else {}),  # where a key for it is made and what the key must allow, for a service that says
    }


def saved(session, owner_id):
    owned = table().owner_id.is_(None) if owner_id is None else table().owner_id == owner_id

    return [shown(row) for row in session.scalars(select(table()).where(owned).order_by(table().name)).all()]


def catalog(session, owner_id):
    """The services that can be connected with one press, each with whether the owner has it connected already."""
    mine = {row["url"]: row["name"] for row in saved(session, owner_id) if row["url"]}

    return [{**entry, "connected_as": mine.get(entry["url"])} for entry in CATALOG]


def name_for(address, taken):
    """A name for a server from its address: the part of it that says whose it is, such as hostinger for
    mcp.hostinger.com. A number is added when the owner has one of that name already."""
    host = (urllib.parse.urlsplit(address).hostname or "server").lower().split(".")
    plain = [part for part in host[:-1] if part not in ("mcp", "api", "www", "app")] or host[:1]
    base = re.sub(r"[^a-z0-9_]", "_", plain[-1])[:20].strip("_") or "server"
    base = base if base[0].isalpha() else f"s{base}"[:20]
    name, number = base, 2

    while name in taken:
        name, number = f"{base[:20]}{number}", number + 1

    return name


def save_remote(session, owner_id, address, name=None, secret=None):
    """Saves a server that is at an address. With no name it is named from the address. secret is the name of the secret
    that holds its key, for a service that is connected with a pasted key and not by signing in."""
    try:
        address = mcp_remote.checked_address(address)
    except Refused as error:
        raise ValueError(str(error).capitalize() + ".")

    mine = saved(session, owner_id)
    name = (name or "").strip().lower() or next((row["name"] for row in mine if row["url"] == address), None) or name_for(address, {row["name"] for row in mine})

    if not NAME.fullmatch(name):
        raise ValueError("Name the server in small letters, digits and underscores, starting with a letter, such as hostinger.")

    if secret and not vault.NAME.fullmatch(secret):
        raise ValueError("Name the secret that holds its key, such as GITHUB_TOKEN.")

    row = find(session, owner_id, name)

    if row is None:
        if len(mine) >= MOST_SERVERS:
            raise ValueError(f"There can be at most {MOST_SERVERS} servers.")

        row = table()(owner_id=owner_id, name=name, command="")
        session.add(row)
    elif row.url != address:
        row.auth = None  # a sign-in is for one address, never carried to another

    row.url, row.command, row.secrets = address, "", [secret] if secret else []
    session.commit()

    return row


def key_name(name):
    """What the secret that holds a server's pasted key is called."""
    return f"{name.upper()}_MCP_KEY"


def key_at(address):
    """Where the owner makes a key for a service, when that is known."""
    return next((entry.get("key_at") for entry in CATALOG if entry["url"] == address), None)


def key_note(address):
    """What the owner should know about making a key for a service, when there is something to know."""
    return next((entry.get("key_note") for entry in CATALOG if entry["url"] == address), None)


def connect(session, owner_id, row, redirect):
    """Connects a server at an address in one go. When it answers, what it offers is returned. When it wants the owner
    signed in first, a sign-in is begun and the address of the service's own sign-in page is returned for their browser."""
    try:
        return {"connected": True, "tools": checked(session, owner_id, row)}
    except NeedsSignIn as asked:
        if row.secrets:
            raise Refused("it did not accept the key. Check that the key is right and has not run out, and paste it again")

        try:
            return {"connected": False, "sign_in": mcp_remote.begin(owner_id, row.name, row.url, redirect, asked.header)}
        except mcp_remote.NeedsKey:
            return {"connected": False, "needs_key": True, "key_at": key_at(row.url), "key_note": key_note(row.url)}  # the page asks for the key there and then


def signed_in(session, word, code):
    """Ends a sign-in the owner has come back from, and keeps what it left with the server it was for. Returns the server's name."""
    owner_id, name, auth = mcp_remote.finish(word, code)
    row = find(session, owner_id, name)

    if row is None:
        raise Refused("the server that sign-in was for is no longer saved")

    row.auth = auth
    session.commit()

    return name


def set_enabled(session, owner_id, name, enabled):
    row = find(session, owner_id, name)

    if row is None:
        return False

    row.enabled = bool(enabled)
    session.commit()

    return True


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

    row.command, row.secrets, row.url, row.auth = command, secrets, None, None  # a program now, whatever it was before
    session.commit()

    return row


def remove(session, owner_id, name):
    row = find(session, owner_id, name)

    if row is None:
        return False

    for key in [key for key in SERVERS if key[:2] == (owner_id, name)]:
        SERVERS.pop(key).stop()

    if (owner_id, name) in REMOTES:
        REMOTES.pop((owner_id, name))[1].stop()

    session.delete(row)
    session.commit()

    return True


@atexit.register
def stop_all():
    for server in SERVERS.values():
        server.stop()
