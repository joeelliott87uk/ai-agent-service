import asyncio
import hashlib
import os
import re
import subprocess
import threading
import uuid
from pathlib import Path

from app.runtime import locks, vault
from app.runtime.types import Tool
from app.tools import file_tools

DEFAULT_IMAGE = "python:3.12-slim"
RUN_TIMEOUT_SECONDS = 60
DEV_DEFAULT_SECONDS = 600
DEV_MAX_SECONDS = 900
DEV_LIMITS = {"memory": "2g", "cpus": "2", "tmp": "1g", "pids": "1024"}
SIZE = re.compile(r"\d{1,5}[mg]")
CPUS = re.compile(r"\d{1,2}(\.\d)?")
# A project's own environment: a Docker volume that holds its Python environment, its global Node packages and its home
# folder. It is kept between commands and between jobs, and it is not in the project folder, so nothing of ours lands in
# the user's files and installs are not slowed by the host's file system. Downloads are kept in one volume all projects share
ENV_PATH = "/env/venv/bin:/env/npm/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
ENV_VARS = {
    "HOME": "/env/home", "VIRTUAL_ENV": "/env/venv", "PATH": ENV_PATH, "NPM_CONFIG_PREFIX": "/env/npm",
    "PIP_CACHE_DIR": "/cache/pip", "npm_config_cache": "/cache/npm",
}
SHARED_CACHE = "agent-cache"
PREPARE_ENV = "[ -x /env/venv/bin/python ] || python3 -m venv /env/venv >/dev/null 2>&1 || true; "  # the Python environment is made the first time it is needed
HAND_OVER = "mkdir -p /env/home /env/npm /cache/pip /cache/npm && chown -R 1000:1000 /env /cache"  # a new volume belongs to root, and the sandbox is an ordinary user
_ready = set()  # environments known to exist, so Docker is only asked once per server process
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


def project_key(workspace):
    return hashlib.sha1(str(Path(workspace).resolve()).encode("utf-8")).hexdigest()[:12]


def env_volume(workspace):
    return f"agent-env-{project_key(workspace)}"


def network_name(workspace):
    """The private network a project's servers share, so its frontend, its API and its database reach each other by name."""
    return f"agent-net-{project_key(workspace)}"


def ensure_env(workspace, image, runner):
    """Makes sure the project's environment exists, and returns its name. The first time, the volume is created and handed
    to the sandbox's user. After that it is only looked up, once for each server process."""
    volume = env_volume(workspace)

    if volume in _ready:
        return volume

    missing = [name for name in (volume, SHARED_CACHE) if runner(["volume", "inspect", name], 30)[0] != 0]

    for name in missing:
        code, output, _ = runner(["volume", "create", name], 30)

        if code != 0:
            raise RuntimeError(f"Docker could not create the project's environment: {shorten(output)[:500]}")

    if missing:
        code, output, _ = runner(["run", "--rm", "--user", "0", "--network", "none", *env_mounts(volume), image, "sh", "-c", HAND_OVER], 120)

        if code != 0:
            raise RuntimeError(f"Docker could not prepare the project's environment: {shorten(output)[:500]}")

    _ready.add(volume)

    return volume


def env_mounts(volume):
    return ["--mount", f"type=volume,source={volume},target=/env", "--mount", f"type=volume,source={SHARED_CACHE},target=/cache"]


def has_network(workspace, runner):
    return runner(["network", "inspect", network_name(workspace)], 15)[0] == 0


def ensure_network(workspace, runner):
    name = network_name(workspace)

    if runner(["network", "inspect", name], 15)[0] != 0:
        code, output, _ = runner(["network", "create", name], 30)

        if code != 0:
            raise RuntimeError(f"Docker could not create the project's network: {shorten(output)[:500]}")

    return name


def sandbox_args(command, network, workspace, name, image, memory="512m", cpus="1", tmp="256m", pids="256", publish=None, env=None, join=None, alias=None, variables=(), secrets=()):
    """Everything the container is allowed to have. Nothing from the host is shared except the workspace folder.
    env is the project's own environment (see ensure_env). join is the project's private network, and alias the name
    other servers on it reach this one by. variables are extra settings the agent gave it, as KEY=value. secrets are
    the names of the user's secrets: only the names are here, and Docker takes each value from its own environment."""
    # A server runs detached, with its one port published on this machine's loopback only, so nothing else on the network can reach it
    server = ["-d", "-p", f"127.0.0.1::{int(publish)}"] if publish else []
    reach = [join, *(["--network-alias", alias] if alias else [])] if join else ["bridge" if network or publish else "none"]

    if env:
        home = [part for key, value in ENV_VARS.items() for part in ("-e", f"{key}={value}")] + env_mounts(env)
        command = PREPARE_ENV + command
    else:
        home = ["-e", "HOME=/tmp"]

    return [
        "run", "--rm", "--name", name, *server,
        "--network", *reach,
        "--memory", memory, "--memory-swap", memory, "--cpus", cpus, "--pids-limit", pids,
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--read-only", "--tmpfs", f"/tmp:rw,{'exec,' if env else ''}mode=1777,size={tmp}",  # scratch space that can run what is put there, for a project's commands
        "--user", "1000:1000", *home, *[part for variable in variables for part in ("-e", variable)], *[part for secret in secrets for part in ("-e", secret)],
        "--mount", f"type=bind,source={workspace},target=/workspace",
        *locks.mounts(workspace),  # what the owner has locked is read-only in here and cannot be moved away, whatever the command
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
        # Secrets go to Docker through its own environment, and the command only names them (-e NAME). So a value is never
        # on a command line, where the system's process list and Docker's own records would show it
        held = vault.current.get()
        process = subprocess.Popen(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **({"env": {**os.environ, **held}} if held else {}))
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


PYTHON_VERSION = re.compile(r"^3\.\d{1,2}(\.\d{1,2})?$")
PYTHON_SECONDS = 600
# Swaps the Python a project's environment is built on. Everything it fetches and makes is in the project's own
# environment volume, so the sandbox image stays as it is and each project can have the version it was written for
SWAP_PYTHON = (
    "set -e; export UV_PYTHON_INSTALL_DIR=/env/python UV_CACHE_DIR=/cache/uv; "
    "[ -x /env/tools/bin/uv ] || {{ python3 -m venv /env/tools >/dev/null && /env/tools/bin/pip install -q uv; }}; "
    "/env/tools/bin/uv python install {version} >/dev/null 2>&1 || /env/tools/bin/uv python install {version}; "
    "rm -rf /env/venv; /env/tools/bin/uv venv --python {version} --seed /env/venv >/dev/null 2>&1; /env/venv/bin/python --version"
)


async def use_python(version, workspace, runner=None):
    """Rebuilds a project's Python environment on the version the project needs, and says which it now is."""
    version = (version or "").strip()

    if not PYTHON_VERSION.match(version):
        raise ValueError("Give the Python version as 3.12 or 3.12.4.")

    said = await run_command(SWAP_PYTHON.format(version=version), True, **({"runner": runner} if runner else {}), workspace=workspace, timeout=PYTHON_SECONDS, dev=True)

    if not said.startswith("Exit code 0."):
        return f"Python {version} could not be set up, and the environment may need setting up again.\n{said}"

    now = said.strip().splitlines()[-1]

    return f"This project's environment now runs {now}, for every command from here on and for later jobs. It starts empty: install the project's packages again."


# What can be asked about Docker on the user's machine. Each only lists: nothing here starts, stops, changes or removes anything
DOCKER_LOOKS = {
    "containers": ["ps", "-a", "--format", "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}\t{{.Size}}"],
    "images": ["images", "--format", "table {{.Repository}}:{{.Tag}}\t{{.Size}}\t{{.CreatedSince}}"],
    "volumes": ["volume", "ls", "--format", "table {{.Name}}\t{{.Driver}}"],
    "disk": ["system", "df"],
    "version": ["version", "--format", "Docker {{.Server.Version}} on {{.Server.Os}}/{{.Server.Arch}}"],
}


async def docker_look(what, runner=None):
    """Lists what Docker on the user's machine holds. The sandbox itself has no Docker in it, so this is asked of the real one."""
    what = (what or "").strip().lower()

    if what not in DOCKER_LOOKS:
        raise ValueError(f"Ask for one of: {', '.join(DOCKER_LOOKS)}.")

    code, output, why = await asyncio.to_thread(runner or run_docker, DOCKER_LOOKS[what], 30)

    if why or code != 0:
        return f"Docker did not answer: {shorten(output)[:800] or why}"

    return shorten(output).strip() or f"Docker has no {what}."


SERVER_HOST, SERVER_KEY = "SERVER_HOST", "SERVER_SSH_KEY"  # the user's secrets that say which server is theirs and how to sign in to it
SERVER_SECONDS = 600
# Signs in to the user's own server and runs one command there. The key is the user's secret: it reaches the sandbox by
# name, is written to a file only the sandbox user can read, and is never in the command the model wrote or in what it
# is shown. A key pasted into a one-line box loses its line breaks, so they are put back. The command goes in as input
# to a shell on the server, so nothing in it has to be quoted for the journey
SERVER_SCRIPT = r"""set -e
umask 077
python3 - <<'KEYFILE'
import os, re
key = os.environ["SERVER_SSH_KEY"].replace("\r", "").strip()
if "\n" not in key:
    found = re.match(r"(-----BEGIN [A-Z0-9 ]+-----)\s*(.+?)\s*(-----END [A-Z0-9 ]+-----)$", key, re.S)
    if found:
        body = re.sub(r"\s+", "", found.group(2))
        key = "\n".join([found.group(1), *[body[at:at + 70] for at in range(0, len(body), 70)], found.group(3)])
open("/tmp/server_key", "w").write(key + "\n")
KEYFILE
mkdir -p /env/ssh
ssh -i /tmp/server_key -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/env/ssh/known_hosts -o ConnectTimeout=20 \
  -p "${SERVER_PORT:-22}" "${SERVER_USER:-root}@${SERVER_HOST}" bash -s <<'REMOTE_@MARK@'
@COMMAND@
REMOTE_@MARK@
"""


def has_server():
    """Whether the user has said which server is theirs and given a key for it."""
    held = vault.current.get()

    return bool(held.get(SERVER_HOST) and held.get(SERVER_KEY))


async def server_command(command, workspace, timeout=None, runner=None):
    """Runs one command on the user's own server, over SSH from the sandbox, and returns what it printed."""
    command = (command or "").strip()

    if not command:
        raise ValueError("Give the command to run on the server.")

    if not has_server():
        raise ValueError(f"No server is set up. The user adds {SERVER_HOST} and {SERVER_KEY} (and SERVER_USER or SERVER_PORT if they are not root and 22) under Secrets.")

    mark = uuid.uuid4().hex[:12]
    script = SERVER_SCRIPT.replace("@MARK@", mark).replace("@COMMAND@", command)
    limit = min(max(int(timeout or 120), 5), SERVER_SECONDS)

    return await run_command(script, True, **({"runner": runner} if runner else {}), workspace=workspace, timeout=limit, dev=True)


GIT_TOKEN = "GITHUB_TOKEN"
GIT_HIDDEN = "[the GitHub token, hidden]"
# How git in the sandbox signs in to GitHub. It is told to ask a helper, and the helper reads the token from the
# environment when git calls it, so the token is never in a command, a setting on disk, or the project's .git folder
GIT_SIGN_IN = (
    "GIT_TERMINAL_PROMPT=0", "GIT_CONFIG_COUNT=2",
    "GIT_CONFIG_KEY_0=credential.https://github.com.helper", "GIT_CONFIG_VALUE_0=!f() { echo username=x-access-token; echo \"password=$GITHUB_TOKEN\"; }; f",
    "GIT_CONFIG_KEY_1=url.https://github.com/.insteadOf", "GIT_CONFIG_VALUE_1=git@github.com:",
)


def git_token():
    return os.environ.get(GIT_TOKEN, "").strip()


def git_told():
    """A line for the command tool's description, only when the service has a GitHub token to give git."""
    if not git_token():
        return ""

    return (
        " With network true, git is signed in to the user's GitHub: fetch, pull, clone and ls-remote work on their private repositories too, so do them yourself "
        "and never ask the user to run them for you. To put work up for review, push it to a branch of its own and open a pull request. "
        "A push straight to the main branch has no review in front of it: the user is asked every time, so only do it when they asked for exactly that."
    )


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
    project = {}

    if dev:  # a project's command has the project's own environment, and with the internet on it can reach the project's servers
        project = {**dev_limits(), "env": await asyncio.to_thread(ensure_env, workspace, image, runner), "secrets": vault.names()}

        if network and await asyncio.to_thread(has_network, workspace, runner):
            project["join"] = network_name(workspace)

        if network and git_token():  # only with the internet on, which the user is asked about
            project["secrets"] = [*project["secrets"], GIT_TOKEN]
            project["variables"] = GIT_SIGN_IN

    code, output, why = await run_killing_on_cancel(name, runner, sandbox_args(command, bool(network), workspace, name, image, **project), limit, name)

    if git_token():
        output = output.replace(git_token(), GIT_HIDDEN)  # whatever a command prints, the token is not shown to the model or the user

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
