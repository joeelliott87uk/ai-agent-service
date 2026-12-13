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

def test_downloads_for_an_agents_own_workspace_are_kept_inside_it(workspace):
    own = workspace / "agents" / "a1"
    own.mkdir(parents=True)

    assert sandbox_tools.cache_home(own) is True

    args = sandbox_args("npm ci", True, own, "n", DEFAULT_IMAGE, cache=sandbox_tools.cache_home(own))

    assert "npm_config_cache=/workspace/.cache/npm" in args and not any("target=/cache" in arg for arg in args)


def test_downloads_for_a_folder_of_the_users_never_land_in_that_folder(workspace, tmp_path_factory):
    project = tmp_path_factory.mktemp("their-site")
    home = sandbox_tools.cache_home(project)

    assert home.is_dir() and home.is_relative_to(workspace / ".cache") and not home.is_relative_to(project)
    assert sandbox_tools.cache_home(project) == home  # the same folder every time, so a second install is still quick

    args = sandbox_args("npm ci", True, project, "n", DEFAULT_IMAGE, cache=home)

    assert "npm_config_cache=/cache/npm" in args and "PIP_CACHE_DIR=/cache/pip" in args and f"type=bind,source={home},target=/cache" in args
    assert not any("/workspace/.cache" in arg for arg in args)


def test_a_command_in_the_users_folder_is_run_with_its_downloads_outside(workspace, tmp_path_factory):
    project = tmp_path_factory.mktemp("their-app")
    docker = FakeDocker()

    asyncio.run(run_command("npm ci", True, docker, workspace=project, dev=True))

    assert "npm_config_cache=/cache/npm" in docker.run_call()[0] and not list(project.iterdir())


def test_the_agent_is_told_what_does_not_carry_over_between_commands(workspace):
    from app.tools.workspace_tools import run_command_tool as workspace_command

    told = workspace_command(workspace, False).description

    assert "/tmp is empty again each time" in told and "at most 10000 characters" in told and "write_file and edit_file" in told
