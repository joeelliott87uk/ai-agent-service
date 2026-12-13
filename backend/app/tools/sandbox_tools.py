import asyncio
import hashlib
import os
import re
import subprocess
import threading
import uuid
from pathlib import Path

from app.runtime.types import Tool
from app.tools import file_tools

DEFAULT_IMAGE = "python:3.12-slim"
RUN_TIMEOUT_SECONDS = 60
DEV_DEFAULT_SECONDS = 600
DEV_MAX_SECONDS = 900
DEV_LIMITS = {"memory": "2g", "cpus": "2", "tmp": "1g", "pids": "1024"}
SIZE = re.compile(r"\d{1,5}[mg]")
CPUS = re.compile(r"\d{1,2}(\.\d)?")
CACHES = ["-e", "PIP_CACHE_DIR=/workspace/.cache/pip", "-e", "npm_config_cache=/workspace/.cache/npm"]
OUTSIDE = ["-e", "PIP_CACHE_DIR=/cache/pip", "-e", "npm_config_cache=/cache/npm"]
PULL_TIMEOUT_SECONDS = 300
MAX_CAPTURE_BYTES = 1_000_000
MAX_OUTPUT_CHARS = 20_000
MAX_COMMAND_CHARS = 10_000
DOCKER_FAILED = 125
NO_DOCKER = "Docker is not installed or not running. Start Docker Desktop and try again."


def setting(name, default, pattern):
    """A limit from the .env file, used only if it is well formed. A typo falls back to the default instead of breaking every command."""
    value = os.environ.get(name, "").strip().lower()

    return value if pattern.fullmatch(value) else default


def dev_limits():
    """What a build or dev server may use. SANDBOX_MEMORY (like 4g), SANDBOX_CPUS (like 4) and SANDBOX_TMP (like 2g) in .env raise it."""
    return {
        "memory": setting("SANDBOX_MEMORY", DEV_LIMITS["memory"], SIZE),
        "cpus": setting("SANDBOX_CPUS", DEV_LIMITS["cpus"], CPUS),
        "tmp": setting("SANDBOX_TMP", DEV_LIMITS["tmp"], SIZE),
        "pids": DEV_LIMITS["pids"],
    }


def dev_max_seconds():
    """The longest one command may run. DEV_MAX_SECONDS in .env changes it, from one minute to two hours."""
    try:
        return min(max(int(os.environ.get("DEV_MAX_SECONDS", "").strip()), 60), 7200)
    except ValueError:
        return DEV_MAX_SECONDS


def image_name():
    return os.environ.get("SANDBOX_IMAGE", "").strip() or DEFAULT_IMAGE


def cache_home(workspace):
    """Where package downloads are kept for a workspace. An agent's own workspace keeps them inside itself. A folder of the
    user's, such as a project on their computer, never does: its downloads go in the app's own storage, so nothing of ours is left in their project."""
    workspace = Path(workspace).resolve()
    ours = file_tools.WORKSPACE.resolve()

    if workspace == ours or workspace.is_relative_to(ours):
        return True

    home = ours / ".cache" / hashlib.sha256(str(workspace).encode("utf-8")).hexdigest()[:16]
    home.mkdir(parents=True, exist_ok=True)

    return home


def sandbox_args(command, network, workspace, name, image, memory="512m", cpus="1", tmp="256m", pids="256", publish=None, cache=False):
    """Everything the container is allowed to have. Nothing from the host is shared except the workspace folder."""
    # A server runs detached, with its one port published on this machine's loopback only, so nothing else on the network can reach it
    server = ["-d", "-p", f"127.0.0.1::{int(publish)}"] if publish else []

    # Package downloads are kept in the workspace, so a second install is fast instead of starting from nothing every command
    if cache is True:
        caches = CACHES
    elif cache:
        caches = [*OUTSIDE, "--mount", f"type=bind,source={cache},target=/cache"]
    else:
        caches = []

    return [
        "run", "--rm", "--name", name, *server,
        "--network", "bridge" if network or publish else "none",
        "--memory", memory, "--memory-swap", memory, "--cpus", cpus, "--pids-limit", pids,
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--read-only", "--tmpfs", f"/tmp:rw,size={tmp}",
        "--user", "1000:1000", "-e", "HOME=/tmp", *caches,
        "--mount", f"type=bind,source={workspace},target=/workspace",
        "-w", "/workspace",
        image, "sh", "-c", command,
    ]


def stop_container(name):
    """Kills a sandbox that is still running, best effort."""
    try:
        subprocess.run(["docker", "kill", name], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


async def run_killing_on_cancel(name, function, *args):
    """Runs the blocking docker call in a thread. A thread cannot be cancelled, so if the run is stopped, kill the container it waits on."""
    try:
        return await asyncio.to_thread(function, *args)
    except asyncio.CancelledError:
        await asyncio.to_thread(stop_container, name)
        raise


def run_docker(args, timeout, name=None, limit=MAX_CAPTURE_BYTES):
    """Runs the docker command. Returns (exit code, output text, why it was stopped or None)."""
    try:
        process = subprocess.Popen(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise RuntimeError(NO_DOCKER)

    chunks = []
    state = {"size": 0, "flooded": False}
    finished = threading.Event()

    def collect():
        for chunk in iter(lambda: process.stdout.read1(65536), b""):
            if state["size"] < limit:
                chunks.append(chunk[: limit - state["size"]])
                state["size"] += len(chunks[-1])
            else:
                state["flooded"] = True
                break

        finished.set()

    reader = threading.Thread(target=collect, daemon=True)
    reader.start()
    finished.wait(timeout)

    why = "output" if state["flooded"] else None if finished.is_set() else "time"

    if why:
        if name:
            stop_container(name)

        process.kill()

    process.wait()
    reader.join(2)

    return process.returncode, b"".join(chunks).decode("utf-8", errors="replace"), why


def shorten(text):
    text = text.strip()

    if len(text) <= MAX_OUTPUT_CHARS:
        return text

    half = MAX_OUTPUT_CHARS // 2

    return f"{text[:half]}\n[... {len(text) - MAX_OUTPUT_CHARS} characters cut ...]\n{text[-half:]}"


def ensure_image(image, runner):
    code, _, _ = runner(["image", "inspect", image], 30)

    if code == 0:
        return

    code, output, _ = runner(["pull", image], PULL_TIMEOUT_SECONDS)

    if code != 0:
        raise RuntimeError(f"Docker could not download the sandbox image {image}: {shorten(output)[:500]}")


async def run_command(command, network=False, runner=run_docker, workspace=None, timeout=None, dev=False):
    command = command or ""

    if not command.strip():
        raise ValueError("Give a command to run.")

    if len(command) > MAX_COMMAND_CHARS:
        raise ValueError(f"The command is too long: the limit is {MAX_COMMAND_CHARS} characters.")

    image = image_name()
    workspace = (workspace or file_tools.WORKSPACE).resolve()
    name = f"agent-sandbox-{uuid.uuid4().hex[:12]}"
    default, ceiling = (DEV_DEFAULT_SECONDS, dev_max_seconds()) if dev else (RUN_TIMEOUT_SECONDS, RUN_TIMEOUT_SECONDS)
    limit = min(timeout or default, ceiling)

    await asyncio.to_thread(ensure_image, image, runner)
    code, output, why = await run_killing_on_cancel(
        name,
        runner, sandbox_args(command, bool(network), workspace, name, image, **({**dev_limits(), "cache": cache_home(workspace)} if dev else {})), limit, name,
    )

    if why == "time":
        return f"Stopped: the command ran for more than {limit} seconds and was killed.\nOutput so far:\n{shorten(output)}"

    if why == "output":
        return f"Stopped: the command printed too much and was killed.\nStart of the output:\n{shorten(output)}"

    if code == DOCKER_FAILED:
        raise RuntimeError(f"Docker could not start the sandbox: {shorten(output)[:500]}")

    return f"Exit code {code}.{' Killed (137): usually out of memory. Raise SANDBOX_MEMORY in .env.' if code == 137 else ''}\n{shorten(output) or '(no output)'}"


def run_command_tool(function=run_command):
    return Tool(
        name="run_command",
        description=(
            "Run a shell command in a throwaway Linux sandbox (Python 3.12 is installed). "
            "Your workspace folder is the working directory, so files you wrote with write_file are there and files the command creates stay there. "
            "There is no internet unless you set network to true. The command stops after 60 seconds. The user is asked to approve every run."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command to run, for example: python script.py"},
                "network": {"type": "boolean", "description": "True only if the command needs the internet, for example to install a package. False otherwise."},
            },
            "required": ["command", "network"],
            "additionalProperties": False,
        },
        function=function,
        timeout=PULL_TIMEOUT_SECONDS + RUN_TIMEOUT_SECONDS + 60,
        needs_approval=True,
    )
