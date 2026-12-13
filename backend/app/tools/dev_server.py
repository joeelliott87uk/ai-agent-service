import asyncio
import hashlib
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from app.runtime.types import Tool
from app.tools import browser_tools, sandbox_tools

LIFETIME_SECONDS = 1800
READY_SECONDS = 90
POLL_SECONDS = 1
LOG_LINES = 80
LOG_CHARS = 8_000
MIN_PORT = 1024
BOUND = re.compile(r"127\.0\.0\.1:(\d+)")


@dataclass
class Server:
    name: str
    host_port: int
    command: str


# One server per agent workspace, so an agent that starts a new one replaces its old one
SERVERS = {}


def container_name(workspace):
    return "agent-server-" + hashlib.sha1(str(Path(workspace).resolve()).encode()).hexdigest()[:10]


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


async def stop(workspace, runner=sandbox_tools.run_docker):
    SERVERS.pop(str(Path(workspace).resolve()), None)
    await docker(["rm", "-f", container_name(workspace)], 30, runner)


async def start(workspace, command, port, runner=sandbox_tools.run_docker, probe=accepts_connections, wait=READY_SECONDS):
    command = (command or "").strip()

    if not command:
        raise ValueError("Give the command that starts the server.")

    if len(command) > sandbox_tools.MAX_COMMAND_CHARS:
        raise ValueError("The command is too long.")

    port = int(port)

    if not MIN_PORT <= port <= 65535:
        raise ValueError(f"The port must be between {MIN_PORT} and 65535.")

    workspace = Path(workspace).resolve()
    name = container_name(workspace)
    image = sandbox_tools.image_name()

    await asyncio.to_thread(sandbox_tools.ensure_image, image, runner)
    await stop(workspace, runner)

    # timeout ends the server by itself, so a forgotten one never runs forever
    wrapped = f"exec timeout {LIFETIME_SECONDS} sh -c {shlex.quote(command)}"
    code, output, _ = await docker(sandbox_tools.sandbox_args(wrapped, True, workspace, name, image, publish=port, cache=sandbox_tools.cache_home(workspace), **sandbox_tools.dev_limits()), 60, runner)

    if code != 0:
        raise RuntimeError(f"Docker could not start the server: {sandbox_tools.shorten(output)[:500]}")

    _, mapping, _ = await docker(["port", name, str(port)], 15, runner)
    found = BOUND.search(mapping)

    if not found:
        await stop(workspace, runner)
        raise RuntimeError("Docker did not publish the port.")

    server = Server(name, int(found.group(1)), command)
    SERVERS[str(workspace)] = server

    for _ in range(max(int(wait / POLL_SECONDS), 1)):
        if not await is_running(name, runner):
            logs = await tail(name, LOG_LINES, runner)
            await stop(workspace, runner)
            return f"The server stopped before it was ready. Its output:\n{logs}"

        if await probe(server.host_port):
            return f"The server is up on port {port} inside the sandbox. Use screenshot_app to look at it and server_logs to read its output. It stops by itself after {LIFETIME_SECONDS // 60} minutes."

        await asyncio.sleep(POLL_SECONDS)

    logs = await tail(name, LOG_LINES, runner)

    return (
        f"The server is running but nothing answered on port {port} within {wait} seconds. "
        f"Check that it listens on 0.0.0.0 (not only localhost) and on port {port}. Its output so far:\n{logs}"
    )


def current(workspace):
    server = SERVERS.get(str(Path(workspace).resolve()))

    if server is None:
        raise RuntimeError("No server is running. Start one with start_server first.")

    return server


async def logs(workspace, lines=LOG_LINES, runner=sandbox_tools.run_docker):
    server = current(workspace)
    state = "running" if await is_running(server.name, runner) else "STOPPED"

    return f"The server is {state}. Latest output:\n{await tail(server.name, min(max(int(lines or LOG_LINES), 1), 500), runner)}"


async def look(workspace, path, full_page, shoot=browser_tools.capture, width=0):
    server = current(workspace)
    # Whatever is given becomes a path on the agent's own server: the host is always fixed
    path = "/" + (path or "").strip().lstrip("/")

    async def capture(url, whole, width=None):
        return await shoot(url, whole, local_port=server.host_port, **({"width": width} if width else {}))

    return await browser_tools.screenshot(f"http://127.0.0.1:{server.host_port}{path}", full_page, shoot=capture, width=width)


def start_server_tool(workspace):
    return Tool(
        name="start_server",
        description=(
            "Start a web server or dev server (npm run dev, python app.py, ...) in the sandbox so you can look at what you built. "
            "Install the packages first with run_command. The server must listen on 0.0.0.0, not only localhost (for Vite use --host 0.0.0.0), on the port you give. "
            "One server at a time: starting another replaces it. It stops by itself after 30 minutes. The user is asked to approve."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The command that starts the server, run from your workspace, for example: cd app && npm run dev -- --host 0.0.0.0 --port 5173"},
                "port": {"type": "integer", "description": "The port the server listens on inside the sandbox, such as 5173 or 8000."},
            },
            "required": ["command", "port"],
            "additionalProperties": False,
        },
        function=lambda command, port: start(workspace, command, port),
        timeout=sandbox_tools.PULL_TIMEOUT_SECONDS + READY_SECONDS + 60,
        needs_approval=True,
        permission="run_command",
    )


def server_logs_tool(workspace):
    return Tool(
        name="server_logs",
        description="Read the latest output of the server you started, and whether it is still running. Use it when a page looks wrong or the server seems stuck.",
        parameters={
            "type": "object",
            "properties": {"lines": {"type": "integer", "description": "How many recent lines, up to 500. Use 80 if unsure."}},
            "required": ["lines"],
            "additionalProperties": False,
        },
        function=lambda lines: logs(workspace, lines),
        permission="run_command",
    )


def stop_server_tool(workspace):
    async def run():
        await stop(workspace)

        return "The server is stopped."

    return Tool(
        name="stop_server",
        description="Stop the server you started.",
        parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        function=run,
        permission="run_command",
    )


def screenshot_app_tool(workspace):
    return Tool(
        name="screenshot_app",
        description=(
            "Look at a page of the server you started with start_server, as a screenshot. Use it to check your UI actually looks right after you build or change it: "
            "look at every page at desktop width and again at phone width before you call the work done. For a site of plain files, serve the folder first "
            "(start_server with: python3 -m http.server 8000 --bind 0.0.0.0 --directory <folder>). It can only open your own running server, not other sites."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "The page on your server, for example / or /settings."},
                "full_page": {"type": "boolean", "description": "True for the whole page (up to a limit), false for just the top."},
                "width": {"type": "integer", "description": browser_tools.WIDTH_HELP},
            },
            "required": ["path", "full_page", "width"],
            "additionalProperties": False,
        },
        function=lambda path, full_page, width=0: look(workspace, path, full_page, width=width),
        timeout=browser_tools.TOOL_TIMEOUT_SECONDS,
        permission="screenshot",
    )
