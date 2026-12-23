import asyncio
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from app.runtime import vault
from app.runtime.types import Tool
from app.tools import browser_tools, sandbox_tools

LIFETIME_SECONDS = 4 * 60 * 60  # a server left running is stopped after this long. SERVER_LIFETIME_SECONDS in .env changes it
READY_SECONDS = 90
POLL_SECONDS = 1
LOG_LINES = 80
LOG_CHARS = 8_000
MIN_PORT = 1024
MOST_SERVERS = 6
MOST_VARIABLES = 30
BOUND = re.compile(r"127\.0\.0\.1:(\d+)")
NAME = re.compile(r"[a-z][a-z0-9-]{0,29}")
IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]{0,80}(:[\w][\w.-]{0,60})?")
VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[^\x00\n]*")
# Ready-made services a project may run beside its own servers. SERVICE_IMAGES in .env, comma separated, replaces the list
SERVICES = ("postgres", "mysql", "mariadb", "redis", "mongo")
DEFAULT_NAME = "web"


@dataclass
class Server:
    name: str  # the container
    host_port: int
    command: str
    port: int = 0
    service: str = DEFAULT_NAME  # the name the agent gave it, which other servers of the project reach it by


# A project's servers, by workspace and then by the name the agent gave each. Starting one with a name in use replaces it
SERVERS = {}


def lifetime():
    try:
        return min(max(int(os.environ.get("SERVER_LIFETIME_SECONDS", "").strip()), 60), 24 * 60 * 60)
    except ValueError:
        return LIFETIME_SECONDS


def services():
    listed = [name.strip().lower() for name in os.environ.get("SERVICE_IMAGES", "").split(",") if name.strip()]

    return tuple(listed) or SERVICES


def container_name(workspace, service=DEFAULT_NAME):
    return f"agent-server-{sandbox_tools.project_key(workspace)}-{service}"


def running(workspace):
    return SERVERS.get(str(Path(workspace).resolve()), {})


async def docker(args, timeout=30, runner=sandbox_tools.run_docker):
    return await asyncio.to_thread(runner, args, timeout)


async def is_running(name, runner):
    code, output, _ = await docker(["inspect", "-f", "{{.State.Running}}", name], 15, runner)

    return code == 0 and output.strip() == "true"


async def accepts_connections(port):
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 2)
    except (OSError, asyncio.TimeoutError):
        return False

    writer.close()

    return True


async def tail(name, lines, runner):
    _, output, _ = await docker(["logs", "--tail", str(lines), name], 20, runner)

    return sandbox_tools.shorten(output)[-LOG_CHARS:] or "(no output yet)"


async def stop(workspace, service=None, runner=sandbox_tools.run_docker):
    """Stops one of a project's servers, or all of them when none is named. Returns the names that were stopped."""
    key = str(Path(workspace).resolve())
    mine = SERVERS.get(key, {})
    names = [service] if service else list(mine) or [DEFAULT_NAME]

    for name in names:
        mine.pop(name, None)
        await docker(["rm", "-f", container_name(workspace, name)], 30, runner)

    if not mine:
        SERVERS.pop(key, None)

        if not service:  # nothing of the project is left running, so its network goes too
            await docker(["network", "rm", sandbox_tools.network_name(workspace)], 15, runner)

    return names


def service_args(name, image, command, port, network, alias, variables, limits):
    """A ready-made service, such as a database. It is given nothing from this machine at all: no folder, and its port
    is published on the loopback only. What it stores lasts as long as it runs."""
    return [
        "run", "--rm", "-d", "--name", name, "--network", network, "--network-alias", alias, "-p", f"127.0.0.1::{int(port)}",
        "--memory", limits["memory"], "--memory-swap", limits["memory"], "--cpus", limits["cpus"], "--pids-limit", limits["pids"],
        "--security-opt", "no-new-privileges", "--stop-timeout", "10", *[part for variable in variables for part in ("-e", variable)],
        image, *(["sh", "-c", command] if command else []),
    ]


def checked(name, command, port, image, variables):
    name = (name or DEFAULT_NAME).strip().lower()
    command, image = (command or "").strip(), (image or "").strip().lower()
    variables = [str(variable) for variable in variables or []]

    if not NAME.fullmatch(name):
        raise ValueError("Give the server a short name in lower case letters, digits and dashes, such as web, api or db.")

    if not command and not image:
        raise ValueError("Give the command that starts the server.")

    if len(command) > sandbox_tools.MAX_COMMAND_CHARS:
        raise ValueError("The command is too long.")

    if image and (not IMAGE.fullmatch(image) or image.split(":")[0] not in services()):
        raise ValueError(f"Only these ready-made services can be started: {', '.join(services())}. Give one with a version, such as postgres:16, or leave image empty to run your own command.")

    if len(variables) > MOST_VARIABLES or not all(VARIABLE.fullmatch(variable) for variable in variables):
        raise ValueError("Give each setting as NAME=value, at most 30 of them.")

    port = int(port)

    if not MIN_PORT <= port <= 65535:
        raise ValueError(f"The port must be between {MIN_PORT} and 65535.")

    return name, command, port, image, variables


async def forget(workspace, runner=sandbox_tools.run_docker):
    """Stops everything a folder had running and removes the environment kept for it. For a folder that was only ever
    a throwaway copy, so nothing of it is left on the machine."""
    stopped = await stop(workspace, None, runner)
    await docker(["volume", "rm", "-f", sandbox_tools.env_volume(workspace)], 30, runner)

    return stopped


async def start(workspace, command, port, runner=sandbox_tools.run_docker, probe=accepts_connections, wait=READY_SECONDS, name=DEFAULT_NAME, image="", env=()):
    service, command, port, image, variables = checked(name, command, port, image, env)
    workspace = Path(workspace).resolve()
    mine = SERVERS.setdefault(str(workspace), {})

    if service not in mine and len(mine) >= MOST_SERVERS:
        raise ValueError(f"A project can have {MOST_SERVERS} servers running at once. Stop one first.")

    container = container_name(workspace, service)
    own = sandbox_tools.image_name()

    await asyncio.to_thread(sandbox_tools.ensure_image, image or own, runner)
    await docker(["rm", "-f", container], 30, runner)  # one with the same name is replaced
    mine.pop(service, None)
    network = await asyncio.to_thread(sandbox_tools.ensure_network, workspace, runner)

    if image:
        args = service_args(container, image, command, port, network, service, variables, sandbox_tools.dev_limits())
    else:
        # timeout ends the server by itself, so a forgotten one never runs forever
        wrapped = f"exec timeout {lifetime()} sh -c {shlex.quote(command)}"
        project = await asyncio.to_thread(sandbox_tools.ensure_env, workspace, own, runner)
        args = sandbox_tools.sandbox_args(wrapped, True, workspace, container, own, publish=port, env=project, join=network, alias=service, variables=variables, secrets=vault.names(), **sandbox_tools.dev_limits())

    code, output, _ = await docker(args, 60, runner)

    if code != 0:
        raise RuntimeError(f"Docker could not start the server: {sandbox_tools.shorten(output)[:500]}")

    _, mapping, _ = await docker(["port", container, str(port)], 15, runner)
    found = BOUND.search(mapping)

    if not found:
        await docker(["rm", "-f", container], 30, runner)
        raise RuntimeError("Docker did not publish the port.")

    server = Server(container, int(found.group(1)), command or image, port, service)
    mine[service] = server

    if image:  # a ready-made service has no timeout inside it, so it is stopped from here when its time is up
        asyncio.get_running_loop().call_later(lifetime(), lambda: asyncio.ensure_future(expire(workspace, service, server, runner)))

    for _ in range(max(int(wait / POLL_SECONDS), 1)):
        if not await is_running(container, runner):
            logs = await tail(container, LOG_LINES, runner)
            mine.pop(service, None)
            await docker(["rm", "-f", container], 30, runner)
            return f"The server stopped before it was ready. Its output:\n{logs}"

        if await probe(server.host_port):
            others = [other for other in mine if other != service]
            return (
                f"The server {service} is up on port {port} inside the sandbox. Your other servers and your commands with network true reach it at {service}:{port}. "
                f"{'Also running: ' + ', '.join(others) + '. ' if others else ''}"
                f"Use screenshot_app to look at a web server and server_logs to read its output. It stays up for {lifetime() // 60} minutes unless you stop it."
            )

        await asyncio.sleep(POLL_SECONDS)

    logs = await tail(container, LOG_LINES, runner)

    return (
        f"The server is running but nothing answered on port {port} within {wait} seconds. "
        f"Check that it listens on 0.0.0.0 (not only localhost) and on port {port}. Its output so far:\n{logs}"
    )


async def expire(workspace, service, server, runner):
    if running(workspace).get(service) is server:
        await stop(workspace, service, runner)


def current(workspace, service=None):
    mine = running(workspace)

    if not mine:
        raise RuntimeError("No server is running. Start one with start_server first.")

    service = (service or "").strip().lower()

    if not service and len(mine) == 1:
        return next(iter(mine.values()))

    if service not in mine:
        raise RuntimeError(f"{'No server is called ' + service if service else 'Say which server'}. Running now: {', '.join(mine)}.")

    return mine[service]


async def logs(workspace, lines=LOG_LINES, runner=sandbox_tools.run_docker, name=None):
    server = current(workspace, name)
    state = "running" if await is_running(server.name, runner) else "STOPPED"

    return f"The server {server.service} is {state}. Latest output:\n{await tail(server.name, min(max(int(lines or LOG_LINES), 1), 500), runner)}"


async def look(workspace, path, full_page, shoot=browser_tools.capture, width=0, server=None):
    server = current(workspace, server)
    # Whatever is given becomes a path on the agent's own server: the host is always fixed
    path = "/" + (path or "").strip().lstrip("/")

    async def capture(url, whole, width=None):
        return await shoot(url, whole, local_port=server.host_port, **({"width": width} if width else {}))

    return await browser_tools.screenshot(f"http://127.0.0.1:{server.host_port}{path}", full_page, shoot=capture, width=width)


# What the browser was left holding after the agent last used its app, by workspace, so a login carries from one use to the next
COOKIES = {}
USE_TIMEOUT_SECONDS = 240


def address(workspace, server, path):
    """Where a page is: (address, the port it is on, the folder whose files may be opened). A path that starts with file:
    is a file in the workspace, opened directly with no server. Anything else is a page on one of the project's servers."""
    path = (path or "").strip()

    if path.lower().startswith("file:"):
        root = Path(workspace).resolve()
        target = (root / path[5:].lstrip("/\\")).resolve()

        if target != root and not target.is_relative_to(root):
            raise PermissionError("Access denied: a file must be inside your workspace.")

        if not target.is_file():
            raise FileNotFoundError(f"{path[5:]} is not a file in your workspace.")

        return target.as_uri(), None, root

    found = current(workspace, server)

    return f"http://127.0.0.1:{found.host_port}/{path.lstrip('/')}", found.host_port, None


async def use_app(workspace, server, path, steps, width=0, full_page=False, printed=False, fresh=False, drive=browser_tools.use):
    """Opens a page of the agent's own app, or a file in its workspace, and uses it as a person would."""
    steps = list(steps or [])

    if len(steps) > browser_tools.MOST_STEPS:
        raise ValueError(f"At most {browser_tools.MOST_STEPS} steps at a time. Do the rest in another call: what you are signed in to carries over.")

    url, port, files = address(workspace, server, path)
    key = str(Path(workspace).resolve())

    if fresh:
        COOKIES.pop(key, None)

    seen = await drive(url, steps, full_page, local_port=port, width=width or None, files=files, printed=printed, cookies=COOKIES.get(key))
    COOKIES[key] = seen["cookies"]

    return browser_tools.report(seen)


def sweep(runner=sandbox_tools.run_docker):
    """Removes servers left running by an earlier server process, which no longer knows about them. Best effort."""
    try:
        _, listed, _ = runner(["ps", "-aq", "--filter", "name=agent-server-"], 20)

        for container in listed.split():
            runner(["rm", "-f", container], 30)

        return len(listed.split())
    except Exception:
        return 0


def start_server_tool(workspace):
    return Tool(
        name="start_server",
        description=(
            "Start a server of your project in the sandbox and keep it running: a web or dev server (npm run dev, python app.py, ...), an API, or a ready-made "
            f"service such as a database. A project can have several running together, up to {MOST_SERVERS}, each with its own name. They share a private network, so one reaches another "
            "by its name and port (an API called api on port 8000 is http://api:8000 to the frontend, a database called db is the host db). "
            "For your own server give the command and leave image empty. Install its packages first with run_command. It must listen on 0.0.0.0, not only localhost "
            "(for Vite use --host 0.0.0.0), on the port you give. "
            f"For a ready-made service give its image with a version ({', '.join(f'{name}' for name in SERVICES)}, for example postgres:16), its port, and its settings in env "
            "(for example POSTGRES_PASSWORD=dev). What it stores lasts while it runs, so load what your app needs after starting it. "
            "Starting a server with a name already in use replaces that one. Servers stay up until you stop them or their time runs out. The user is asked to approve."
            + vault.told()
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "A short name for this server, such as web, api or db. Other servers reach it by this name."},
                "command": {"type": "string", "description": "The command that starts your own server, run from your workspace, for example: cd app && npm run dev -- --host 0.0.0.0 --port 5173. Empty for a ready-made service that starts by itself."},
                "port": {"type": "integer", "description": "The port the server listens on inside the sandbox, such as 5173, 8000 or 5432."},
                "image": {"type": "string", "description": "Empty for your own server. For a ready-made service, its image with a version, such as postgres:16 or redis:7."},
                "env": {"type": "array", "items": {"type": "string"}, "description": "Settings for the server, each as NAME=value. Empty if it needs none."},
            },
            "required": ["name", "command", "port", "image", "env"],
            "additionalProperties": False,
        },
        function=lambda name, command, port, image, env: start(workspace, command, port, name=name, image=image, env=env),
        timeout=sandbox_tools.PULL_TIMEOUT_SECONDS + READY_SECONDS + 60,
        needs_approval=True,
        permission="run_command",
    )


def server_logs_tool(workspace):
    return Tool(
        name="server_logs",
        description="Read the latest output of a server you started, and whether it is still running. Use it when a page looks wrong or a server seems stuck.",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "The server's name. Empty when only one is running."},
                "lines": {"type": "integer", "description": "How many recent lines, up to 500. Use 80 if unsure."},
            },
            "required": ["name", "lines"],
            "additionalProperties": False,
        },
        function=lambda name, lines: logs(workspace, lines, name=name),
        permission="run_command",
    )


def stop_server_tool(workspace):
    async def run(name):
        stopped = await stop(workspace, (name or "").strip().lower() or None)

        return f"Stopped: {', '.join(stopped)}."

    return Tool(
        name="stop_server",
        description="Stop a server you started, or all of them.",
        parameters={
            "type": "object",
            "properties": {"name": {"type": "string", "description": "The server's name. Empty to stop every server of this project."}},
            "required": ["name"],
            "additionalProperties": False,
        },
        function=run,
        permission="run_command",
    )


def use_app_tool(workspace):
    return Tool(
        name="use_app",
        description=(
            "Use a page of your own app the way a person does, in a real browser, and see what happened. Give the page and a list of steps: click, type into a field, "
            "choose from a list, press a key, wait for some words to appear, or go to another page. Then you get a screenshot of where it ended, how each step went, "
            "and every error in the page's console and every request that failed. Use it to prove a flow works, not only that a page loads: sign up, log in, "
            "submit a form, add something and see it listed. Name a thing by what a person sees: its label, its placeholder, or the words on the button or link "
            "(a CSS selector also works). A step that fails ends the steps, and the picture shows the page as it was then. What you sign in to carries over to "
            "your next use_app, until you set fresh to true. "
            "The step tab presses the Tab key as many times as its text says and reports where the keyboard went each time and whether the focus could be seen, "
            "which is how to check a page works without a mouse. Set print to true to see the page as it prints. "
            "To open a file in your workspace with no server at all, give path as file: followed by its path, such as file:site/index.html, and leave server empty. "
            "It can only open your own running servers and your own files, not other sites."
        ),
        parameters={
            "type": "object",
            "properties": {
                "server": {"type": "string", "description": "The name of the server to open. Empty when only one is running, or when opening a file."},
                "path": {"type": "string", "description": "The page to start on, for example / or /login. Or file: and a path in your workspace, such as file:site/index.html."},
                "steps": {
                    "type": "array",
                    "description": "What to do on the page, in order. Empty to only look at it and read its console.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string", "enum": ["click", "type", "select", "hover", "press", "wait", "goto", "tab"], "description": "click, hover: on the target. type: put text into the target field. select: choose the option called text in the target list. press: press the key named in text, such as Enter or Escape. wait: until the words in text appear. goto: open the page whose path is in target. tab: press Tab the number of times in text."},
                            "target": {"type": "string", "description": "What on the page the step is for, as a person would name it: the label of a field, the words on a button or link. Empty for press, wait and tab."},
                            "text": {"type": "string", "description": "What to type, the option to choose, the key to press, the words to wait for, or how many times to press Tab. Empty for click and hover."},
                        },
                        "required": ["action", "target", "text"],
                        "additionalProperties": False,
                    },
                },
                "width": {"type": "integer", "description": browser_tools.WIDTH_HELP},
                "full_page": {"type": "boolean", "description": "True for the whole page in the picture (up to a limit), false for just what fits in the window."},
                "print": {"type": "boolean", "description": "True to see the page as it prints. False otherwise."},
                "fresh": {"type": "boolean", "description": "True to start as a new visitor, signed out, with nothing remembered. False to carry on from your last use."},
            },
            "required": ["server", "path", "steps", "width", "full_page", "print", "fresh"],
            "additionalProperties": False,
        },
        function=lambda server, path, steps, width, full_page, print, fresh: use_app(workspace, server, path, steps, width, full_page, print, fresh),
        timeout=USE_TIMEOUT_SECONDS,
        permission="screenshot",
    )


def screenshot_app_tool(workspace):
    return Tool(
        name="screenshot_app",
        description=(
            "Look at a page of the server you started with start_server, as a screenshot. Use it to check your UI actually looks right after you build or change it: "
            "look at every page at desktop width and again at phone width before you call the work done. For a site of plain files, serve the folder first "
            "(start_server with the command: python3 -m http.server 8000 --bind 0.0.0.0 --directory <folder>). To click, type or fill in a form, to read the page's console, or to open a file with no server, use use_app. It can only open your own running server, not other sites."
        ),
        parameters={
            "type": "object",
            "properties": {
                "server": {"type": "string", "description": "The name of the server to open. Empty when only one is running."},
                "path": {"type": "string", "description": "The page on your server, for example / or /settings."},
                "full_page": {"type": "boolean", "description": "True for the whole page (up to a limit), false for just the top."},
                "width": {"type": "integer", "description": browser_tools.WIDTH_HELP},
            },
            "required": ["server", "path", "full_page", "width"],
            "additionalProperties": False,
        },
        function=lambda server, path, full_page, width=0: look(workspace, path, full_page, width=width, server=server),
        timeout=browser_tools.TOOL_TIMEOUT_SECONDS,
        permission="screenshot",
    )
