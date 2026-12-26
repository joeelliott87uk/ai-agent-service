"""Trying a project's API from the Code window: requests kept as files, sent from here, and checked.

A request is one small JSON file in the project's api-requests folder, so requests are saved, shared and put back with
the rest of the code, and a folder inside it is a collection. Values that change from place to place (the address of
the server, a key) are written as {{name}} and filled from an environment when the request is sent. Environments are
a file beside the requests. Values marked private are kept in a second file, which git is told to leave out, so a key
is never sent to GitHub with the requests that use it.

Requests are sent by this server, not by the page, so they reach a server on this computer and are not stopped by a
browser's rules about other sites.
"""

import json
import re
import time
from pathlib import Path

import httpx

from app.runtime.servers import Refused

FOLDER = "api-requests"
ENVIRONMENTS = "environments.json"
PRIVATE = "private.json"
HIDDEN = "***"  # what a private value is shown as, and what is sent back to mean "the one you have"
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
BODIES = ("none", "json", "text", "form", "multipart")
SEND_SECONDS = 30
MOST_BODY = 2_000_000  # how much of an answer is kept, in bytes
MOST_REQUESTS = 2000
MOST_UPLOAD = 50_000_000  # the most one file sent in a body can weigh, in bytes
MOST_IMPORT = 5_000_000
AGENT_BODY = 6000  # how much of an answer an agent is given
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.()-]*")  # a request's or a collection's name, which is also a file's
VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\}\}")
OPENAPI_METHODS = ("get", "post", "put", "patch", "delete")


def home(project):
    return Path(project.path) / FOLDER


def file_of(project, path):
    """The file a request is kept in, from its path inside the folder: a name, or a collection and a name. Each part
    has to be a plain name, so nothing reaches outside the folder."""
    parts = path.replace("\\", "/").removesuffix(".json").split("/")

    if not 1 <= len(parts) <= 3 or not all(NAME.fullmatch(part) and not part.endswith(".") for part in parts):
        raise Refused("Name a request, and its collection, with letters, digits, spaces, dots, dashes and underscores.")

    if len(parts) == 1 and f"{parts[0]}.json" in (ENVIRONMENTS, PRIVATE):
        raise Refused("That name is taken by this folder's own files.")

    return home(project).joinpath(*parts[:-1], f"{parts[-1]}.json")


def tidy(request):
    """A request as it is kept: only what a request has, each part the kind of thing it should be."""
    pairs = lambda found: [{"name": str(pair.get("name", "")), "value": str(pair.get("value", "")), "on": bool(pair.get("on", True))} for pair in found or [] if isinstance(pair, dict) and str(pair.get("name", "")).strip()]
    method = str(request.get("method", "GET")).upper()
    body = request.get("body") if isinstance(request.get("body"), dict) else {}
    checks = []

    for check in request.get("checks") or []:
        if isinstance(check, dict) and check.get("kind") in CHECKS:
            checks.append({"kind": check["kind"], "path": str(check.get("path", "")), "value": str(check.get("value", ""))})

    return {
        "method": method if method in METHODS else "GET", "url": str(request.get("url", "")).strip(),
        "query": pairs(request.get("query")), "headers": pairs(request.get("headers")),
        "body": {"kind": body.get("kind") if body.get("kind") in BODIES else "none", "text": str(body.get("text", ""))},
        "checks": checks,
    }


def read_json(file, otherwise):
    try:
        found = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return otherwise

    return found if isinstance(found, type(otherwise)) else otherwise


def write_json(file, value):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def read(project, path):
    file = file_of(project, path)

    if not file.is_file():
        raise LookupError("Request not found")

    return tidy(read_json(file, {}))


def save(project, path, request):
    file = file_of(project, path)

    if not file.is_file() and sum(1 for _ in home(project).rglob("*.json")) >= MOST_REQUESTS:
        raise Refused(f"There are {MOST_REQUESTS} requests here already.")

    write_json(file, tidy(request))


def remove(project, path):
    file = file_of(project, path)

    if not file.is_file():
        raise LookupError("Request not found")

    file.unlink()

    if file.parent != home(project) and not any(file.parent.iterdir()):  # a collection with nothing left in it goes too
        file.parent.rmdir()


def environments(project):
    """Every environment with its values. A private value is with the rest, marked, and is the only kind hidden when shown."""
    shared = read_json(home(project) / ENVIRONMENTS, {})
    private = read_json(home(project) / PRIVATE, {})
    found = {}

    for name in list(shared) + [name for name in private if name not in shared]:
        values = {str(key): {"value": str(value), "private": False} for key, value in (shared.get(name) or {}).items()} if isinstance(shared.get(name), dict) else {}

        if isinstance(private.get(name), dict):
            values.update({str(key): {"value": str(value), "private": True} for key, value in private[name].items()})

        found[str(name)] = values

    return found


def keep_private_out(project):
    """Tells git to leave the file of private values out, the first time there is one."""
    top = Path(project.path)
    line = f"{FOLDER}/{PRIVATE}"
    ignore = top / ".gitignore"
    before = ignore.read_text(encoding="utf-8", errors="replace") if ignore.is_file() else ""

    if line not in before.splitlines():
        ignore.write_text(before + ("" if before.endswith("\n") or not before else "\n") + line + "\n", encoding="utf-8", newline="\n")


def set_environments(project, wanted):
    """Sets every environment: the whole of them. A private value sent back as it was shown, hidden, keeps the one there is."""
    had = environments(project)
    shared, private = {}, {}

    for name, values in wanted.items():
        name = name.strip()

        if not NAME.fullmatch(name):
            raise Refused("Name an environment with letters, digits, spaces, dots, dashes and underscores.")

        shared[name], private[name] = {}, {}

        for key, entry in values.items():
            if not VARIABLE.fullmatch("{{" + key + "}}"):
                raise Refused(f"{key} cannot be the name of a value. Use letters, digits, dots, dashes and underscores, starting with a letter.")

            if entry["private"]:
                private[name][key] = had.get(name, {}).get(key, {}).get("value", "") if entry["value"] == HIDDEN else entry["value"]
            else:
                shared[name][key] = entry["value"]

    write_json(home(project) / ENVIRONMENTS, shared)

    if any(private.values()) or (home(project) / PRIVATE).is_file():
        keep_private_out(project)
        write_json(home(project) / PRIVATE, {name: values for name, values in private.items() if values})


def listing(project):
    """Every saved request, by collection, and the environments with their private values hidden."""
    top = home(project)
    requests = []

    for file in sorted(top.rglob("*.json")) if top.is_dir() else []:
        inside = file.relative_to(top)

        if len(inside.parts) > 3 or (len(inside.parts) == 1 and inside.name in (ENVIRONMENTS, PRIVATE)):
            continue

        found = tidy(read_json(file, {}))
        requests.append({"path": inside.with_suffix("").as_posix(), "collection": "/".join(inside.parts[:-1]), "name": inside.stem, "method": found["method"], "url": found["url"]})

    shown = {name: {key: {**entry, "value": HIDDEN if entry["private"] else entry["value"]} for key, entry in values.items()} for name, values in environments(project).items()}

    return {"requests": requests[:MOST_REQUESTS], "environments": shown, "methods": list(METHODS), "checks": list(CHECKS)}


def filled(text, values, missing):
    def one(match):
        if match.group(1) not in values:
            missing.add(match.group(1))
            return match.group(0)

        return values[match.group(1)]

    return VARIABLE.sub(one, text)


def at(found, path):
    """The value at a dotted path in what JSON gave, such as items.0.id. Raises LookupError when there is none."""
    for part in [part for part in path.split(".") if part != ""]:
        if isinstance(found, list) and part.lstrip("-").isdigit() and -len(found) <= int(part) < len(found):
            found = found[int(part)]
        elif isinstance(found, dict) and part in found:
            found = found[part]
        else:
            raise LookupError(path)

    return found


def as_text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


# What an answer can be checked for. Each is given the check and the answer, and says whether it held and what it found
def check_status(check, answer):
    return str(answer["status"]) == check["value"].strip(), f"it was {answer['status']}"


def check_contains(check, answer):
    return check["value"] in answer["body"], "the text is there" if check["value"] in answer["body"] else "the text is not there"


def check_json(check, answer):
    try:
        found = at(json.loads(answer["body"]), check["path"])
    except ValueError:
        return False, "the answer is not JSON"
    except LookupError:
        return False, f"there is no {check['path']}"

    return as_text(found) == check["value"], f"it was {as_text(found)[:200]}"


def check_time(check, answer):
    try:
        return answer["ms"] <= float(check["value"]), f"it took {answer['ms']} ms"
    except ValueError:
        return False, "the time to beat is not a number"


CHECKS = {"status": check_status, "contains": check_contains, "json": check_json, "time": check_time}


def parts_of(project, text):
    """The parts of a form that can carry files, from its lines: name=value for a value, and name=@path for a file of
    the project. A file is only ever taken from inside the project."""
    top = Path(project.path).resolve()
    fields, files = {}, []

    for line in (line.strip() for line in text.splitlines()):
        name, equals, value = line.partition("=")

        if not line or not equals or not name.strip():
            continue

        if not value.startswith("@"):
            fields[name.strip()] = value
            continue

        file = (top / value[1:].strip().replace("\\", "/")).resolve()

        if not file.is_relative_to(top) or not file.is_file():
            raise Refused(f"{value[1:].strip()} is not a file in this project.")

        if file.stat().st_size > MOST_UPLOAD:
            raise Refused(f"{file.name} is too big to send from here.")

        files.append((name.strip(), (file.name, file.read_bytes())))

    if not fields and not files:
        raise Refused("The form has nothing in it. Write name=value on a line, or name=@file for a file of the project.")

    return fields or None, files or None


def send(project, request, environment=None):
    """Sends a request, with its {{values}} filled from an environment, and returns the answer with how each check went."""
    request = tidy(request)
    values = {key: entry["value"] for key, entry in environments(project).get(environment or "", {}).items()}
    missing = set()
    fill = lambda text: filled(text, values, missing)

    url = fill(request["url"])
    query = [(fill(pair["name"]), fill(pair["value"])) for pair in request["query"] if pair["on"]]
    headers = {fill(pair["name"]): fill(pair["value"]) for pair in request["headers"] if pair["on"]}
    body = fill(request["body"]["text"]) if request["body"]["kind"] != "none" else None

    if missing:
        raise Refused(f"{', '.join(sorted(missing))} {'has' if len(missing) == 1 else 'have'} no value in {environment or 'any environment: choose one'}.")

    if not re.match(r"https?://", url, re.IGNORECASE):
        raise Refused("The address has to start with http:// or https://.")

    content = None

    if request["body"]["kind"] == "json":
        try:
            json.loads(body)
        except ValueError as error:
            raise Refused(f"The body is not JSON: {error}")

        content = body.encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    elif request["body"]["kind"] == "text":
        content = body.encode("utf-8")
    elif request["body"]["kind"] == "form":
        content = "&".join(line.strip() for line in body.splitlines() if line.strip()).encode("utf-8")
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

    fields, files = None, None

    if request["body"]["kind"] == "multipart":
        fields, files = parts_of(project, body)

    started = time.monotonic()

    try:
        with httpx.Client(timeout=SEND_SECONDS, follow_redirects=True) as client:
            with client.stream(request["method"], url, params=query or None, headers=headers, content=content, data=fields, files=files) as response:
                taken, size = [], 0

                for piece in response.iter_bytes():
                    size += len(piece)

                    if sum(len(part) for part in taken) < MOST_BODY:
                        taken.append(piece)

                raw = b"".join(taken)[:MOST_BODY]
                kind = response.headers.get("content-type", "")
                text = kind.startswith("text/") or any(word in kind for word in ("json", "xml", "javascript", "html", "x-www-form-urlencoded")) or not kind

                answer = {
                    "status": response.status_code, "reason": response.reason_phrase, "ms": round((time.monotonic() - started) * 1000), "size": size, "cut": size > len(raw),
                    "headers": [{"name": name, "value": value} for name, value in response.headers.items()], "kind": kind, "address": str(response.url),
                    "body": raw.decode(response.encoding or "utf-8", errors="replace") if text else "", "binary": not text,
                }
    except httpx.TimeoutException:
        raise Refused(f"Nothing answered within {SEND_SECONDS} seconds.")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, UnicodeError) as error:
        raise Refused(f"It could not be sent: {str(error) or type(error).__name__}. Is the server running at that address?")

    answer["checks"] = []

    for check in request["checks"]:
        held, found = CHECKS[check["kind"]](check, answer)
        answer["checks"].append({**check, "held": held, "found": found})

    return answer


def run_all(project, collection=None, environment=None):
    """Sends every saved request, or every one in a collection, one after another, and says how each went."""
    results = []

    for saved in listing(project)["requests"]:
        if collection is not None and saved["collection"] != collection:
            continue

        try:
            answer = send(project, read(project, saved["path"]), environment)
            failed = [check for check in answer["checks"] if not check["held"]]
            results.append({"path": saved["path"], "method": saved["method"], "status": answer["status"], "ms": answer["ms"], "checks": len(answer["checks"]), "failed": [f"{check['kind']} {check['path']} {check['value']}: {check['found']}".replace("  ", " ") for check in failed], "error": ""})
        except Refused as error:
            results.append({"path": saved["path"], "method": saved["method"], "status": None, "ms": None, "checks": 0, "failed": [], "error": str(error)})

    return results


def plain(name, otherwise):
    """A name from somewhere else, made into one a request or a collection can have here."""
    made = re.sub(r"[^A-Za-z0-9 _.()-]+", " ", str(name or "")).strip(" .")
    made = re.sub(r"\s+", " ", made)[:80].strip()

    return made if made and NAME.fullmatch(made) else otherwise


def from_postman(item):
    """One request of a Postman collection, as a request is kept here."""
    asked = item.get("request") or {}

    if isinstance(asked, str):
        asked = {"url": asked}

    url = asked.get("url") or ""
    pairs = lambda found: [{"name": str(pair.get("key", "")), "value": str(pair.get("value") or ""), "on": not pair.get("disabled")} for pair in found or [] if isinstance(pair, dict)]
    query = pairs(url.get("query")) if isinstance(url, dict) else []
    address = (url.get("raw") or "") if isinstance(url, dict) else str(url)
    headers = pairs(asked.get("header") if isinstance(asked.get("header"), list) else [])
    held = asked.get("body") or {}
    body = {"kind": "none", "text": ""}

    if held.get("mode") == "raw" and held.get("raw"):
        is_json = ((held.get("options") or {}).get("raw") or {}).get("language") == "json" or any(pair["name"].lower() == "content-type" and "json" in pair["value"] for pair in headers)
        body = {"kind": "json" if is_json else "text", "text": held["raw"]}
    elif held.get("mode") == "urlencoded":
        body = {"kind": "form", "text": "\n".join(f"{pair['name']}={pair['value']}" for pair in pairs(held.get("urlencoded")) if pair["on"])}
    elif held.get("mode") == "formdata":
        body = {"kind": "multipart", "text": "\n".join(f"{part.get('key', '')}=@{part.get('src') or ''}" if part.get("type") == "file" else f"{part.get('key', '')}={part.get('value') or ''}" for part in held.get("formdata") or [] if isinstance(part, dict) and not part.get("disabled"))}

    auth = asked.get("auth") or {}

    if auth.get("type") == "bearer":
        token = next((part.get("value") for part in auth.get("bearer") or [] if isinstance(part, dict) and part.get("key") == "token"), "{{token}}")
        headers.append({"name": "Authorization", "value": f"Bearer {token}", "on": True})

    return tidy({"method": asked.get("method") or "GET", "url": address.split("?")[0] if query else address, "query": query, "headers": headers, "body": body})


def import_postman(project, text):
    """Brings a Postman collection in as request files, its folders as collections, and its own variables as an
    environment of its name. Returns how many requests were brought in."""
    if len(text) > MOST_IMPORT:
        raise Refused("That file is too big to be a collection.")

    try:
        collection = json.loads(text)
        items = collection["item"]
        title = plain((collection.get("info") or {}).get("name"), "Imported")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused("That is not a Postman collection. Export one from Postman as Collection v2.1 and choose that file.")

    made = 0

    def walk(items, folders):
        nonlocal made

        for number, item in enumerate(items if isinstance(items, list) else [], 1):
            if not isinstance(item, dict):
                continue

            if isinstance(item.get("item"), list):
                walk(item["item"], [*folders, plain(item.get("name"), f"Folder {number}")])
            elif "request" in item:
                # A request is kept at most two folders deep here. Folders further in are joined into one name
                inside = [title, " - ".join(folders)[:80].strip(" .-")] if folders else [title]
                name, taken = plain(item.get("name"), f"Request {number}"), 1

                while file_of(project, "/".join([*inside, name if taken == 1 else f"{name} ({taken})"])).is_file():
                    taken += 1

                save(project, "/".join([*inside, name if taken == 1 else f"{name} ({taken})"]), from_postman(item))
                made += 1

    walk(items, [])

    values = {str(one.get("key")): {"value": str(one.get("value") or ""), "private": False} for one in collection.get("variable") or [] if isinstance(one, dict) and VARIABLE.fullmatch("{{" + str(one.get("key")) + "}}")}

    if values:
        had = environments(project)
        set_environments(project, {**{name: {key: {**entry, "value": HIDDEN if entry["private"] else entry["value"]} for key, entry in found.items()} for name, found in had.items()}, title: {**values, **{key: {**entry, "value": HIDDEN if entry["private"] else entry["value"]} for key, entry in had.get(title, {}).items()}}})

    if not made:
        raise Refused("That collection has no requests in it.")

    return made


def example(schema, every, depth=0):
    """A small value that fits a schema, to start a request's body from."""
    if "$ref" in schema:
        schema = every.get(schema["$ref"].split("/")[-1], {})

    if depth > 4 or not isinstance(schema, dict):
        return None

    if "example" in schema:
        return schema["example"]

    for several in ("anyOf", "oneOf", "allOf"):
        if schema.get(several):
            return example(schema[several][0], every, depth + 1)

    kind = schema.get("type")

    if kind == "object" or "properties" in schema:
        return {name: example(part, every, depth + 1) for name, part in (schema.get("properties") or {}).items()}

    if kind == "array":
        return [example(schema.get("items") or {}, every, depth + 1)]

    return {"string": schema.get("default", ""), "integer": schema.get("default", 0), "number": schema.get("default", 0), "boolean": schema.get("default", False)}.get(kind)


def routes(project):
    """The routes of the project's servers that are running and describe themselves (as FastAPI does), each ready to
    be made into a request."""
    from app.runtime import servers

    found = []

    for server in servers.listing(project):
        if not server.get("address"):
            continue

        try:
            described = httpx.get(server["address"].rstrip("/") + "/openapi.json", timeout=4, follow_redirects=True).json()
            every = (described.get("components") or {}).get("schemas") or {}
            paths = described["paths"]
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
            continue

        for path, methods in paths.items():
            for method, about in methods.items() if isinstance(methods, dict) else []:
                if method not in OPENAPI_METHODS or not isinstance(about, dict):
                    continue

                schema = ((((about.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("schema"))
                body = json.dumps(example(schema, every), indent=2) if schema else ""

                found.append({
                    "server": server["name"], "method": method.upper(), "path": path, "about": about.get("summary") or "",
                    "request": tidy({"method": method.upper(), "url": server["address"].rstrip("/") + path, "body": {"kind": "json" if body else "none", "text": body}, "checks": [{"kind": "status", "value": "200"}]}),
                })

    return found


def told(answer):
    """An answer as an agent is given it."""
    lines = [f"{answer['status']} {answer['reason']} in {answer['ms']} ms, {answer['size']} bytes, {answer['kind'] or 'no type given'}"]
    lines += [f"Check {'held' if check['held'] else 'FAILED'}: {check['kind']} {check['path']} {check['value']} ({check['found']})".replace("  ", " ") for check in answer["checks"]]
    lines.append("(the body is not text)" if answer["binary"] else answer["body"][:AGENT_BODY] + ("\n(the rest is left out)" if len(answer["body"]) > AGENT_BODY else ""))

    return "\n".join(lines)


def agent_tools(engine, project_id):
    """Sending the requests the owner has saved, for an agent that is working on the API they try. It sends only what
    is saved, never one of its own making, and the owner is asked first: a request can change things at the other end."""
    from sqlalchemy.orm import Session

    from app.persistence.models import Project
    from app.runtime.types import Tool

    def with_project(work):
        def run(**given):
            with Session(engine) as own:
                project = own.get(Project, project_id)

                if project is None:
                    return "Error: the project is no longer open."

                try:
                    return work(project, **given)
                except (Refused, LookupError) as error:
                    return f"Error: {error}"

        return run

    def saved_requests(project):
        found = listing(project)

        return "\n".join([f"{request['path']}: {request['method']} {request['url']}" for request in found["requests"]] + [f"Environments: {', '.join(found['environments']) or 'none'}"]) if found["requests"] else "No requests are saved in this project yet."

    def send_request(project, request, environment=None):
        return told(send(project, read(project, request), environment))

    return [
        Tool(
            name="saved_requests",
            description="List the API requests the user has saved in this project (in its api-requests folder), and the environments their values come from.",
            parameters={"type": "object", "properties": {}},
            function=with_project(saved_requests),
            permission="read_file",
        ),
        Tool(
            name="send_request",
            description=(
                "Send one of the user's saved API requests and get back the status, how its checks went and the body. Use it to check an API after you change it. "
                "A request can change things at the server it is sent to, so the user is asked first. To send something that is not saved, write its file in api-requests and ask the user to look."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "request": {"type": "string", "description": "The request, as saved_requests lists it, such as users/list."},
                    "environment": {"type": "string", "description": "The environment its {{values}} are filled from. Leave out when it uses none."},
                },
                "required": ["request"],
            },
            function=with_project(send_request),
            timeout=SEND_SECONDS + 15,
            permission="run_command",
            needs_approval=True,
        ),
    ]


def in_use(project):
    return home(project).is_dir()
