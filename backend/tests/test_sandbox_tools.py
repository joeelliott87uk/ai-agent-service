import asyncio

import pytest

from app.tools import file_tools, sandbox_tools
from app.tools.sandbox_tools import (
    DEFAULT_IMAGE, MAX_OUTPUT_CHARS, NO_DOCKER, run_command, run_command_tool, run_docker, sandbox_args, shorten,
)


class FakeDocker:
    """Stands in for the docker command: records every call and answers from a script."""

    def __init__(self, run_result=(0, "hello\n", None), image_present=True, pull_code=0):
        self.calls = []
        self.run_result = run_result
        self.image_present = image_present
        self.pull_code = pull_code

    def __call__(self, args, timeout, name=None):
        self.calls.append((list(args), timeout, name))

        if args[:2] == ["image", "inspect"]:
            return (0 if self.image_present else 1), "", None

        if args[0] == "pull":
            return self.pull_code, "pull output", None

        return self.run_result

    def run_call(self):
        return next(call for call in self.calls if call[0][0] == "run")


@pytest.fixture(autouse=True)
def workspace(monkeypatch, tmp_path):
    monkeypatch.setattr(file_tools, "WORKSPACE", tmp_path)
    monkeypatch.delenv("SANDBOX_IMAGE", raising=False)

    return tmp_path


def run(command, network=False, docker=None):
    docker = docker or FakeDocker()

    return asyncio.run(run_command(command, network, docker)), docker


def test_the_container_gets_no_network_and_tight_limits_by_default(workspace):
    args = sandbox_args("python x.py", False, workspace, "box", DEFAULT_IMAGE)

    assert args[args.index("--network") + 1] == "none"
    for flag in ["--rm", "--read-only", "--cap-drop", "--pids-limit", "--memory", "--cpus", "--security-opt"]:
        assert flag in args
    assert args[args.index("--cap-drop") + 1] == "ALL"
    assert "--privileged" not in args


def test_the_network_is_only_on_when_asked_for(workspace):
    args = sandbox_args("pip install x", True, workspace, "box", DEFAULT_IMAGE)

    assert args[args.index("--network") + 1] == "bridge"


def test_only_the_workspace_folder_is_shared_and_no_secrets_are_passed(workspace):
    args = sandbox_args("ls", False, workspace, "box", DEFAULT_IMAGE)

    mounts = [args[i + 1] for i, value in enumerate(args) if value in ("--mount", "-v", "--volume")]
    assert mounts == [f"type=bind,source={workspace},target=/workspace"]
    assert [args[i + 1] for i, value in enumerate(args) if value == "-e"] == ["HOME=/tmp"]
    assert "--env-file" not in args


def test_the_command_goes_to_the_container_as_one_argument_never_through_the_host_shell(workspace):
    nasty = "echo hi; rm -rf / && $(whoami) `id`"

    args = sandbox_args(nasty, False, workspace, "box", DEFAULT_IMAGE)

    assert args[-3:] == ["sh", "-c", nasty]
    assert args.count(nasty) == 1


def test_a_normal_run_reports_the_exit_code_and_output(workspace):
    text, docker = run("python hello.py")

    assert text == "Exit code 0.\nhello"
    args, timeout, name = docker.run_call()
    assert timeout == 60 and name.startswith("agent-sandbox-")
    assert f"source={workspace}" in " ".join(args)


def test_a_failing_command_still_returns_its_output_for_the_agent_to_read():
    text, _ = run("false", docker=FakeDocker(run_result=(2, "boom", None)))

    assert text == "Exit code 2.\nboom"


def test_silence_is_reported():
    text, _ = run("true", docker=FakeDocker(run_result=(0, "", None)))

    assert text == "Exit code 0.\n(no output)"


def test_a_command_that_runs_too_long_is_reported_with_its_output_so_far():
    text, _ = run("sleep 999", docker=FakeDocker(run_result=(-9, "partial", "time")))

    assert "ran for more than 60 seconds" in text and "partial" in text


def test_a_command_that_floods_output_is_stopped():
    text, _ = run("yes", docker=FakeDocker(run_result=(-9, "y\ny\n", "output")))

    assert "printed too much" in text


def test_long_output_keeps_the_start_and_the_end():
    long = "A" * 15_000 + "MIDDLE" * 5_000 + "Z" * 15_000

    cut = shorten(long)

    assert cut.startswith("A") and cut.endswith("Z")
    assert "characters cut" in cut
    assert len(cut) < MAX_OUTPUT_CHARS + 100


def test_a_missing_image_is_downloaded_first():
    docker = FakeDocker(image_present=False)

    run("ls", docker=docker)

    assert [call[0][0] for call in docker.calls] == ["image", "pull", "run"]


def test_a_failed_download_is_explained():
    with pytest.raises(RuntimeError, match="could not download"):
        run("ls", docker=FakeDocker(image_present=False, pull_code=1))


def test_docker_refusing_to_start_is_an_error_not_a_command_result():
    with pytest.raises(RuntimeError, match="could not start the sandbox"):
        run("ls", docker=FakeDocker(run_result=(125, "Cannot connect to the Docker daemon", None)))


def test_the_image_can_be_changed_in_the_env_file(monkeypatch):
    monkeypatch.setenv("SANDBOX_IMAGE", "node:22-slim")

    _, docker = run("node -v")

    assert "node:22-slim" in docker.run_call()[0]


@pytest.mark.parametrize("command, message", [("", "Give a command"), ("   ", "Give a command"), ("x" * 10_001, "too long")])
def test_empty_and_huge_commands_are_refused_before_docker_is_touched(command, message):
    docker = FakeDocker()

    with pytest.raises(ValueError, match=message):
        asyncio.run(run_command(command, False, docker))

    assert docker.calls == []


def test_the_tool_always_asks_and_names_both_things_it_needs():
    tool = run_command_tool()

    assert tool.name == "run_command"
    assert tool.needs_approval is True
    assert tool.parameters["required"] == ["command", "network"]
    assert tool.timeout > 360


def test_a_missing_docker_gives_a_clear_message(monkeypatch):
    def nothing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(sandbox_tools.subprocess, "Popen", nothing)

    with pytest.raises(RuntimeError, match=NO_DOCKER):
        run_docker(["ps"], 5)

class Fresh(FakeDocker):
    """Docker on a machine where the project's environment and network do not exist yet."""

    def __init__(self, **options):
        super().__init__(**options)
        self.made = set()

    def __call__(self, args, timeout, name=None):
        if args[0] in ("volume", "network") and args[1] == "inspect":
            self.calls.append((list(args), timeout, name))

            return (0 if args[2] in self.made else 1), "", None

        if args[0] in ("volume", "network") and args[1] == "create":
            self.made.add(args[2])

        return super().__call__(args, timeout, name)


@pytest.fixture(autouse=True)
def nothing_remembered(monkeypatch):
    monkeypatch.setattr(sandbox_tools, "_ready", set())


def test_a_projects_command_runs_in_the_projects_own_environment(workspace, tmp_path_factory):
    project = tmp_path_factory.mktemp("their-app")
    docker = Fresh()

    asyncio.run(run_command("pip install flask", True, docker, workspace=project, dev=True))

    volume = sandbox_tools.env_volume(project)
    args = docker.run_call()[0]  # the first run hands the new volume to the sandbox's user
    job = [call[0] for call in docker.calls if call[0][0] == "run"][-1]

    assert [call[0][:3] for call in docker.calls if call[0][0] == "volume"] == [
        ["volume", "inspect", volume], ["volume", "inspect", "agent-cache"], ["volume", "create", volume], ["volume", "create", "agent-cache"],
    ]
    assert args[:5] == ["run", "--rm", "--user", "0", "--network"] and args[-1].startswith("mkdir -p /env/home") and "chown -R 1000:1000 /env /cache" in args[-1]
    assert f"type=volume,source={volume},target=/env" in job and "type=volume,source=agent-cache,target=/cache" in job
    assert {"HOME=/env/home", "VIRTUAL_ENV=/env/venv", "NPM_CONFIG_PREFIX=/env/npm", "PIP_CACHE_DIR=/cache/pip", "npm_config_cache=/cache/npm"} <= set(job)
    assert next(part for part in job if part.startswith("PATH=")).startswith("PATH=/env/venv/bin:/env/npm/bin:")
    assert job[-1] == "[ -x /env/venv/bin/python ] || python3 -m venv /env/venv >/dev/null 2>&1 || true; pip install flask"
    assert job[job.index("--user") + 1] == "1000:1000" and "--read-only" in job  # still an ordinary user in a locked-down sandbox
    assert not list(project.iterdir())  # and nothing of ours is left in their folder


def test_the_environment_is_kept_and_only_looked_up_once(workspace, tmp_path_factory):
    project = tmp_path_factory.mktemp("their-app")
    docker = Fresh()

    asyncio.run(run_command("pip install flask", True, docker, workspace=project, dev=True))
    asyncio.run(run_command("python app.py", False, docker, workspace=project, dev=True))

    assert sum(call[0][:2] == ["volume", "create"] for call in docker.calls) == 2 and sum(call[0][:2] == ["volume", "inspect"] for call in docker.calls) == 2
    assert sandbox_tools.env_volume(project) == sandbox_tools.env_volume(project) != sandbox_tools.env_volume(workspace)  # one for each project, the same every time


def test_scratch_space_can_run_what_is_put_there_only_for_a_projects_commands(workspace):
    asked = FakeDocker()
    asyncio.run(run_command("sh /tmp/x.sh", False, asked, workspace=workspace, dev=True))

    assert "/tmp:rw,exec,mode=1777,size=1g" in asked.run_call()[0]
    assert "/tmp:rw,mode=1777,size=256m" in sandbox_args("python x.py", False, workspace, "box", DEFAULT_IMAGE)


def test_a_command_with_the_internet_on_reaches_the_projects_servers(workspace, tmp_path_factory):
    project = tmp_path_factory.mktemp("their-app")
    docker = Fresh()
    docker.made.add(sandbox_tools.network_name(project))

    asyncio.run(run_command("python migrate.py", True, docker, workspace=project, dev=True))
    asyncio.run(run_command("python offline.py", False, docker, workspace=project, dev=True))
    runs = [call[0] for call in docker.calls if call[0][0] == "run" and "--user" in call[0] and call[0][call[0].index("--user") + 1] == "1000:1000"]

    assert runs[0][runs[0].index("--network") + 1] == sandbox_tools.network_name(project)
    assert runs[1][runs[1].index("--network") + 1] == "none"  # with the internet off it reaches nothing at all


def test_a_project_with_no_servers_gets_the_ordinary_internet(workspace, tmp_path_factory):
    project = tmp_path_factory.mktemp("their-app")
    docker = Fresh()

    asyncio.run(run_command("pip install flask", True, docker, workspace=project, dev=True))
    job = [call[0] for call in docker.calls if call[0][0] == "run"][-1]

    assert job[job.index("--network") + 1] == "bridge"


def test_a_volume_docker_cannot_make_is_reported(workspace):
    class Broken(Fresh):
        def __call__(self, args, timeout, name=None):
            return (1, "no space left", None) if args[:2] == ["volume", "create"] else super().__call__(args, timeout, name)

    with pytest.raises(RuntimeError, match="could not create the project's environment: no space left"):
        asyncio.run(run_command("ls", False, Broken(), workspace=workspace, dev=True))


def test_the_agent_is_told_what_does_not_carry_over_between_commands(workspace):
    from app.tools.workspace_tools import run_command_tool as workspace_command

    told = workspace_command(workspace, False).description

    assert "/tmp is empty again each time" in told and "at most 10000 characters" in told and "write_file and edit_file" in told
    assert "pip install just works and stays installed" in told and "Do not make a virtual environment in the workspace" in told


# --- the files a command leaves behind are named ---

def test_a_command_says_which_files_it_made_changed_and_removed(tmp_path, monkeypatch):
    from app.runtime.runs import Run
    from app.tools import workspace_tools

    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "old.txt").write_text("x")
    (tmp_path / "node_modules").mkdir()

    async def build(command, network, workspace=None, timeout=None, dev=False):
        (workspace / "dist").mkdir()
        (workspace / "dist" / "index.html").write_text("<h1>Hi</h1>")
        (workspace / "package.json").write_text('{"name": "site"}')
        (workspace / "old.txt").unlink()
        (workspace / "node_modules" / "left-pad.js").write_text("x")  # an installed package is not the agent's work

        return "Exit code 0.\nbuilt"

    monkeypatch.setattr(workspace_tools.sandbox_tools, "run_command", build)
    result = asyncio.run(workspace_tools.run_command_tool(tmp_path, None).function("npm run build", False, 0))

    assert result == "Exit code 0.\nbuilt\nFiles made: dist/index.html\nFiles changed: package.json\nFiles removed: old.txt"

    run = Run()
    run.record({"kind": "tool", "name": "run_command", "arguments": {"command": "npm run build"}})

    assert 0 <= run.snapshot()["step_seconds"] <= run.snapshot()["seconds"] + 1

    run.record({"kind": "result", "name": "run_command", "arguments": {"command": "npm run build"}, "result": result})

    assert run.events[-1]["status"] == "ok" and run.events[-1]["files"] == {"made": "dist/index.html", "changed": "package.json", "removed": "old.txt"}


def test_a_command_that_touches_nothing_adds_nothing_and_many_files_are_counted(tmp_path):
    from app.tools.workspace_tools import files_touched, listing

    before = listing(tmp_path)

    assert files_touched(before, listing(tmp_path)) == "" and files_touched(None, before) == ""

    for number in range(11):
        (tmp_path / f"page{number:02}.html").write_text("x")

    assert files_touched(before, listing(tmp_path)) == "\nFiles made: page00.html, page01.html, page02.html, page03.html, page04.html, page05.html, page06.html, page07.html and 3 more"


# --- git in a command is signed in to the user's GitHub, without the token ever being shown ---

def test_a_network_command_signs_git_in_with_the_service_token_and_never_shows_it(tmp_path, monkeypatch):
    import io

    from app.tools import sandbox_tools

    token = "ghp_exampleTokenForTheTest0123456789abcd"
    started = []

    class Ran:
        returncode = 0

        def __init__(self, args, **options):
            started.append(args)
            self.stdout = io.BytesIO(f"From https://x-access-token:{token}@github.com/joe/site\n * branch main -> FETCH_HEAD\n".encode())

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(sandbox_tools.subprocess, "Popen", Ran)
    monkeypatch.setattr(sandbox_tools, "_ready", {sandbox_tools.env_volume(tmp_path)})
    monkeypatch.setattr(sandbox_tools, "has_network", lambda workspace, runner: False)
    monkeypatch.setenv("GITHUB_TOKEN", token)

    said = asyncio.run(sandbox_tools.run_command("git fetch origin main", True, workspace=tmp_path, dev=True))
    args = next(args for args in started if args[1] == "run")

    assert args[args.index("GITHUB_TOKEN") - 1] == "-e" and not any(token in part for part in args)  # by name only: the value is never on a command line
    assert "GIT_CONFIG_KEY_0=credential.https://github.com.helper" in args and "GIT_TERMINAL_PROMPT=0" in args
    assert 'GIT_CONFIG_VALUE_0=!f() { echo username=x-access-token; echo "password=$GITHUB_TOKEN"; }; f' in args  # the helper reads it when git asks
    assert "GIT_CONFIG_VALUE_1=git@github.com:" in args  # a remote written the ssh way is reached the same way
    assert token not in said and "https://x-access-token:[the GitHub token, hidden]@github.com/joe/site" in said
    assert "git is signed in to the user's GitHub" in sandbox_tools.git_told()

    started.clear()
    asyncio.run(sandbox_tools.run_command("git status", False, workspace=tmp_path, dev=True))

    assert not any("GITHUB_TOKEN" in part or "GIT_CONFIG" in part for part in started[-1])  # with the internet off it is given nothing

    monkeypatch.delenv("GITHUB_TOKEN")
    started.clear()
    asyncio.run(sandbox_tools.run_command("git fetch", True, workspace=tmp_path, dev=True))

    assert not any("GIT_CONFIG" in part for part in started[-1]) and sandbox_tools.git_told() == ""



# --- a project's environment runs the Python the project was written for ---

def test_the_python_version_of_a_projects_environment_can_be_set(tmp_path):
    from app.tools import sandbox_tools

    ran = []

    def docker(args, timeout, name=None, limit=None):
        ran.append(args)

        return (0, "Python 3.12.8\n", None) if args[0] == "run" and "uv python install 3.12" in args[-1] else (0, "", None)

    said = asyncio.run(sandbox_tools.use_python(" 3.12 ", tmp_path, docker))
    command = next(args for args in ran if args[0] == "run" and "uv" in args[-1])

    assert said == "This project's environment now runs Python 3.12.8, for every command from here on and for later jobs. It starts empty: install the project's packages again."
    assert "--network" in command and "none" not in command[command.index("--network") + 1]  # it has to fetch the version
    assert "UV_PYTHON_INSTALL_DIR=/env/python" in command[-1] and "uv venv --python 3.12 --seed /env/venv" in command[-1]  # all of it inside the project's own environment
    assert "{" not in command[-1].replace("|| {", "").replace("; };", "") or "{version}" not in command[-1]

    def fails(args, timeout, name=None, limit=None):
        return (1, "error: No download found for request: cpython-3.99", None) if args[0] == "run" and "uv" in args[-1] else (0, "", None)

    assert asyncio.run(sandbox_tools.use_python("3.99", tmp_path, fails)).startswith("Python 3.99 could not be set up")

    for wrong in ("", "2.7", "3", "latest", "3.12; rm -rf /"):
        with pytest.raises(ValueError, match="Give the Python version as 3.12 or 3.12.4."):
            asyncio.run(sandbox_tools.use_python(wrong, tmp_path, docker))


# --- the agent can see what Docker on the user's machine holds, and only see ---

def test_docker_on_the_users_machine_can_be_listed_and_nothing_else():
    from app.tools import sandbox_tools

    asked = []

    def docker(args, timeout, name=None, limit=None):
        asked.append(args)

        return (0, "NAMES   IMAGE      STATUS\nlab-api python:3.12 Up 2 hours\n", None) if args[0] == "ps" else (1, "Cannot connect to the Docker daemon", None)

    assert asyncio.run(sandbox_tools.docker_look("Containers", docker)) == "NAMES   IMAGE      STATUS\nlab-api python:3.12 Up 2 hours"
    assert asked[0][:2] == ["ps", "-a"]
    assert asyncio.run(sandbox_tools.docker_look("disk", docker)) == "Docker did not answer: Cannot connect to the Docker daemon"
    assert sorted(sandbox_tools.DOCKER_LOOKS) == ["containers", "disk", "images", "version", "volumes"]
    assert not any(word in args for args in sandbox_tools.DOCKER_LOOKS.values() for word in ("rm", "stop", "kill", "run", "exec", "prune", "start", "pull"))

    with pytest.raises(ValueError, match="Ask for one of: containers, images, volumes, disk, version."):
        asyncio.run(sandbox_tools.docker_look("rm -f lab-api", docker))


# --- a push for a pull request is one thing, a push straight to the main branch another ---

def repo(folder, branch="main", default=None):
    (folder / ".git" / "refs" / "remotes" / "origin").mkdir(parents=True)
    (folder / ".git" / "HEAD").write_text(f"ref: refs/heads/{branch}\n")

    if default:
        (folder / ".git" / "refs" / "remotes" / "origin" / "HEAD").write_text(f"ref: refs/remotes/origin/{default}\n")

    return folder


@pytest.mark.parametrize("branch, command, wanted", [
    ("main", "git status && git fetch origin main", None),
    ("fix-nav", "git push -u origin fix-nav", None),  # work put up for a pull request
    ("fix-nav", "git push", None),
    ("fix-nav", "git push --force-with-lease origin HEAD", None),
    ("fix-nav", "git add -A && git commit -m x && git push origin HEAD:refs/heads/fix-nav", None),
    ("main", "echo push; git log", None),
    ("main", "git push", "main"),
    ("main", "git commit -am x && git push origin HEAD", "main"),
    ("fix-nav", "git push origin fix-nav:main", "main"),
    ("fix-nav", "git push --force origin +fix-nav:master", "master"),
    ("fix-nav", "git push origin fix-nav main", "main"),
    ("fix-nav", "git push --all origin", "every branch"),
    ("fix-nav", "cd site && git push", "the branch it is on, which could not be told"),
    ("fix-nav", "git -C ../other push", "the branch it is on, which could not be told"),
])
def test_a_push_straight_to_a_main_branch_is_told_from_a_push_for_review(tmp_path, branch, command, wanted):
    from app.runtime.pushes import direct_push

    assert direct_push(command, repo(tmp_path, branch)) == wanted


def test_the_main_branch_is_the_one_the_repository_says_and_a_direct_push_is_never_covered_by_an_earlier_yes(tmp_path):
    from app.runtime.approvals import DIRECT_PUSH, can_remember
    from app.runtime.pushes import direct_push

    live = repo(tmp_path, "production", default="production")

    assert direct_push("git push", live) == "production" and direct_push("git push origin fix:production", live) == "production"
    assert direct_push("git push", tmp_path / "nowhere") == "the branch it is on, which could not be told"

    assert can_remember("run_command", {"command": "git push -u origin fix-nav", "network": True}) is True
    assert can_remember("run_command", {"command": "git push", "network": True, DIRECT_PUSH: "main"}) is False


# --- the agent can work on the user's own server, once they have given a key for it ---

def test_a_command_runs_on_the_users_server_with_their_key_and_only_when_they_have_set_one_up(tmp_path):
    from app.runtime import vault
    from app.runtime.types import Tool
    from app.tools import sandbox_tools, workspace_tools

    allowed = [Tool(name="run_command", description="x", parameters={"type": "object", "properties": {}}, function=lambda: "")]

    assert "server_command" not in [tool.name for tool in workspace_tools.with_workspace(allowed, tmp_path, True)]  # no server, no tool

    with pytest.raises(ValueError, match="No server is set up. The user adds SERVER_HOST and SERVER_SSH_KEY"):
        asyncio.run(sandbox_tools.server_command("uptime", tmp_path))

    token = vault.current.set({"SERVER_HOST": "203.0.113.9", "SERVER_SSH_KEY": "-----BEGIN OPENSSH PRIVATE KEY----- AAAA -----END OPENSSH PRIVATE KEY-----"})
    ran = []

    def docker(args, timeout, name=None, limit=None):
        ran.append(args)

        return (0, "up 41 days\n", None)

    try:
        tools = {tool.name: tool for tool in workspace_tools.with_workspace(allowed, tmp_path, True)}
        said = asyncio.run(sandbox_tools.server_command("cd /srv/app && git pull\necho \"it's $HOME\"", tmp_path, 0, docker))
    finally:
        vault.current.reset(token)

    script = next(args for args in ran if args[0] == "run")
    words = script[-1]

    assert tools["server_command"].needs_approval is True and "real server with real users and data" in tools["server_command"].description
    assert said.startswith("Exit code 0.") and "up 41 days" in said
    assert '"${SERVER_USER:-root}@${SERVER_HOST}" bash -s <<' in words and "cd /srv/app && git pull\necho \"it's $HOME\"\nREMOTE_" in words  # the command goes in untouched
    assert "AAAA" not in " ".join(script) and "SERVER_SSH_KEY" in script and script[script.index("SERVER_SSH_KEY") - 1] == "-e"  # the key by name only
    assert "--network" in script and "StrictHostKeyChecking=accept-new" in words and "umask 077" in words

    with pytest.raises(ValueError, match="Give the command to run on the server."):
        asyncio.run(sandbox_tools.server_command("  ", tmp_path))
