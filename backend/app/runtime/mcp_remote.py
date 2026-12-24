"""Tool servers that live at an address on the internet, and signing in to them.

A service such as a hosting company or an issue tracker runs its own tool server and gives it an address. Connecting to
one should take the owner one press: they give the address, or pick the service from a list, and the rest is worked out
here. The server is asked what it offers. If it says who must be signed in first, it also says where its sign-in is, the
app introduces itself there, and the owner's browser is sent to the service's own sign-in page. When they come back the
app holds a key for that one service, which it renews by itself. No key is ever typed, shown, or sent to a model.

Nothing here knows any one service. It follows the same published rules for every one of them: how a tool server is
spoken to over the web, how it says where to sign in, and how an app signs someone in without holding their password.
A service that does not let apps introduce themselves is connected with a key the owner pastes once, kept with their
other secrets.
"""

import base64
import hashlib
import json
import logging
import re
import secrets as random
import threading
import time
import urllib.parse

import httpx

LOG = logging.getLogger("uvicorn.error")
PROTOCOL = "2025-06-18"
START_SECONDS = 30
CALL_SECONDS = 180
PENDING_SECONDS = 600  # how long a sign-in that was begun may take to come back
RENEW_BEFORE = 60  # a key this close to running out is renewed before it is used
APP_NAME = "AI Agent Service"
LOCAL = ("localhost", "127.0.0.1", "::1")
RESOURCE = re.compile(r'resource_metadata="?([^",\s]+)"?')

pending = {}  # the sign-ins that have begun and not come back yet, by the word that proves it is the same one
pending_lock = threading.Lock()


class Refused(Exception):
    """The server could not be reached, did not answer, or answered with an error."""


class NeedsKey(Refused):
    """The service has no way for an app to sign its owner in by itself. It is connected with a key the owner makes there."""


class NeedsSignIn(Refused):
    """The server will not answer until its owner has signed in. header is what it said about where to do that."""

    def __init__(self, header=""):
        super().__init__("it needs you to sign in first")
        self.header = header or ""


def checked_address(address):
    """An address a tool server can be at: a secure one, or one on this computer. Anything else is refused, so that what
    a server says about where to sign in can never send a request somewhere it should not go."""
    try:
        parts = urllib.parse.urlsplit((address or "").strip())
        fine = parts.hostname and parts.username is None and (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL))
    except ValueError:
        fine = False

    if not fine:
        raise Refused("that is not an address a tool server can be at. It starts with https://")

    return urllib.parse.urlunsplit(parts._replace(fragment=""))


def origin_of(address):
    parts = urllib.parse.urlsplit(address)

    return f"{parts.scheme}://{parts.netloc}"


def fetch_json(client, address):
    """What is published at an address, when it is there and is what it should be. None otherwise."""
    try:
        reply = client.get(checked_address(address), headers={"Accept": "application/json", "MCP-Protocol-Version": PROTOCOL})

        return reply.json() if reply.status_code == 200 and isinstance(reply.json(), dict) else None
    except (httpx.HTTPError, ValueError, Refused):
        return None


def well_known(address, name):
    """Where a service publishes something about itself, by the two ways the rules allow: with its own path after the
    well-known name, and at the top of its site."""
    parts = urllib.parse.urlsplit(address)
    path = parts.path.rstrip("/")
    top = f"{parts.scheme}://{parts.netloc}/.well-known/{name}"

    return [f"{top}{path}", top] if path else [top]


def discover(client, address, header=""):
    """Where to sign in for a tool server: what it protects, and the sign-in service's own description of itself. A
    server that publishes nothing is taken to do its own signing in, at the usual places on its own site."""
    named = RESOURCE.search(header or "")
    protected = None

    for place in ([named.group(1)] if named else []) + well_known(address, "oauth-protected-resource"):
        protected = fetch_json(client, place)

        if protected:
            break

    issuer = next(iter((protected or {}).get("authorization_servers") or []), None) or origin_of(address)
    service = None

    for place in well_known(issuer, "oauth-authorization-server") + well_known(issuer, "openid-configuration") + [f"{issuer.rstrip('/')}/.well-known/openid-configuration"]:
        service = fetch_json(client, place)

        if service and service.get("authorization_endpoint") and service.get("token_endpoint"):
            break

        service = None

    if service is None:
        top = origin_of(issuer)
        service = {"authorization_endpoint": f"{top}/authorize", "token_endpoint": f"{top}/token", "registration_endpoint": f"{top}/register"}

    return {
        "resource": (protected or {}).get("resource") or address,
        "authorize": checked_address(service["authorization_endpoint"]), "token": checked_address(service["token_endpoint"]),
        "register": service.get("registration_endpoint") and checked_address(service["registration_endpoint"]),
        "scopes": " ".join((protected or {}).get("scopes_supported") or []),
    }


def introduce(client, found, redirect):
    """The app introduces itself to a sign-in service and is given a name there. A service that has no way to do that
    cannot be signed in to like this."""
    if not found["register"]:
        raise NeedsKey("this service does not let an app sign you in by itself. Paste a key from it instead")

    try:
        reply = client.post(found["register"], json={
            "client_name": APP_NAME, "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none",
        })
        made = reply.json() if reply.status_code in (200, 201) else None
    except (httpx.HTTPError, ValueError):
        made = None

    if not isinstance(made, dict) or not made.get("client_id"):
        raise NeedsKey("this service does not let an app sign you in by itself. Paste a key from it instead")

    return {"client_id": made["client_id"], "client_secret": made.get("client_secret")}


def begin(owner_id, name, address, redirect, header="", client=None):
    """Starts a sign-in: finds where it is done, introduces the app there, and returns the address of the service's own
    sign-in page for the owner's browser. What is needed to finish is kept here until they come back."""
    own = client or httpx.Client(timeout=START_SECONDS, follow_redirects=False)

    try:
        found = discover(own, address, header)
        app = introduce(own, found, redirect)
    finally:
        if client is None:
            own.close()

    proof = random.token_urlsafe(48)
    word = random.token_urlsafe(24)

    with pending_lock:
        for old in [old for old, kept in pending.items() if kept["until"] < time.monotonic()]:
            pending.pop(old)

        pending[word] = {"owner_id": owner_id, "name": name, "proof": proof, "redirect": redirect, "until": time.monotonic() + PENDING_SECONDS, **found, **app}

    asked = {
        "response_type": "code", "client_id": app["client_id"], "redirect_uri": redirect, "state": word, "resource": found["resource"],
        "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(proof.encode()).digest()).rstrip(b"=").decode(), "code_challenge_method": "S256",
        **({"scope": found["scopes"]} if found["scopes"] else {}),
    }

    return f"{found['authorize']}{'&' if '?' in found['authorize'] else '?'}{urllib.parse.urlencode(asked)}"


def kept_from(reply, before):
    """What is kept after a sign-in or a renewal: the key, the one that renews it, and when it runs out."""
    if not isinstance(reply, dict) or not reply.get("access_token"):
        raise Refused("the service did not give a key")

    lasts = reply.get("expires_in")

    return {
        **before, "access_token": reply["access_token"], "refresh_token": reply.get("refresh_token") or before.get("refresh_token"),
        "expires_at": time.time() + float(lasts) if isinstance(lasts, (int, float)) and lasts > 0 else None,
    }


def finish(word, code, client=None):
    """Ends a sign-in the owner has come back from: the code they were given is swapped for a key. Returns whose server
    it was for, its name, and what to keep for it. The word works once."""
    with pending_lock:
        kept = pending.pop(word or "", None)

    if kept is None or kept["until"] < time.monotonic():
        raise Refused("that sign-in was not started here, or took too long. Start it again")

    own = client or httpx.Client(timeout=START_SECONDS, follow_redirects=False)

    try:
        reply = own.post(kept["token"], data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": kept["redirect"], "client_id": kept["client_id"],
            "code_verifier": kept["proof"], "resource": kept["resource"], **({"client_secret": kept["client_secret"]} if kept["client_secret"] else {}),
        }, headers={"Accept": "application/json"})
        given = reply.json() if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        given = None
    finally:
        if client is None:
            own.close()

    auth = kept_from(given, {"client_id": kept["client_id"], "client_secret": kept["client_secret"], "token": kept["token"], "resource": kept["resource"]})

    return kept["owner_id"], kept["name"], auth


def renewed(auth, client=None):
    """The same sign-in with a fresh key, got with the one that renews it. Raises NeedsSignIn when it cannot be renewed."""
    if not auth.get("refresh_token") or not auth.get("token"):
        raise NeedsSignIn()

    own = client or httpx.Client(timeout=START_SECONDS, follow_redirects=False)

    try:
        reply = own.post(auth["token"], data={
            "grant_type": "refresh_token", "refresh_token": auth["refresh_token"], "client_id": auth["client_id"], "resource": auth.get("resource") or "",
            **({"client_secret": auth["client_secret"]} if auth.get("client_secret") else {}),
        }, headers={"Accept": "application/json"})
        given = reply.json() if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        given = None
    finally:
        if client is None:
            own.close()

    try:
        return kept_from(given, auth)
    except Refused:
        raise NeedsSignIn()


def answer_in(reply, number):
    """The answer to one request, from a reply that is either the answer itself or a stream of messages with it among them."""
    if "text/event-stream" in reply.headers.get("content-type", ""):
        for line in reply.text.splitlines():
            if line.startswith("data:"):
                try:
                    message = json.loads(line[5:].strip())
                except ValueError:
                    continue

                if isinstance(message, dict) and message.get("id") == number:
                    return message

        return None

    try:
        message = reply.json()
    except ValueError:
        return None

    return message if isinstance(message, dict) else None


class Remote:
    """One tool server at an address, spoken to over the web. It answers to the same few calls as a server that is a
    program on this machine, so whatever uses one can use the other. key() gives the key to send, if there is one, and
    is asked each time, so a renewed key is used at once."""

    def __init__(self, address, key=None, client=None):
        self.address = checked_address(address)
        self.key = key or (lambda: None)
        self.client = client or httpx.Client(timeout=CALL_SECONDS, follow_redirects=False)
        self.session = None
        self.count = 0
        self.tools = None
        self.started = False
        self.lock = threading.Lock()

    def alive(self):
        return True  # there is nothing here to have stopped: every request stands on its own

    def stop(self):
        self.client.close()

    def post(self, message, seconds):
        key = self.key()
        headers = {
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": PROTOCOL,
            **({"Authorization": f"Bearer {key}"} if key else {}), **({"Mcp-Session-Id": self.session} if self.session else {}),
        }

        try:
            reply = self.client.post(self.address, json=message, headers=headers, timeout=seconds)
        except httpx.HTTPError as error:
            raise Refused(f"it could not be reached: {type(error).__name__}")

        if reply.status_code in (401, 403) and (reply.status_code == 401 or "www-authenticate" in reply.headers):
            raise NeedsSignIn(reply.headers.get("www-authenticate", ""))

        if reply.status_code >= 400:
            raise Refused(f"it answered {reply.status_code}")

        self.session = reply.headers.get("mcp-session-id") or self.session

        return reply

    def start(self):
        with self.lock:
            if self.started:
                return

            self.ask("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "ai-agent-service", "version": "1"}}, START_SECONDS, starting=True)
            self.post({"jsonrpc": "2.0", "method": "notifications/initialized"}, START_SECONDS)
            self.started = True

    def ask(self, method, params, seconds, starting=False):
        if not starting:
            self.start()

        self.count += 1
        number = self.count
        answer = answer_in(self.post({"jsonrpc": "2.0", "id": number, "method": method, "params": params}, seconds), number)

        if answer is None:
            raise Refused("it answered with something that could not be read")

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
