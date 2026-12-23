import asyncio

import pytest

from app.tools import dev_server, sandbox_tools


class Docker:
    """Stands in for the docker command for a project's servers: it keeps the containers, volumes and networks it was told to make."""

    def __init__(self):
        self.calls = []
        self.containers = {}  # name -> the port published for it
        self.made = set()
        self.dies = set()  # names of servers that stop straight after starting
        self.next_port = 40000

    def __call__(self, args, timeout, name=None):
        args = list(args)
        self.calls.append(args)

        if args[0] in ("volume", "network") and args[1] == "inspect":
            return (0 if args[2] in self.made else 1), "", None

        if args[0] in ("volume", "network") and args[1] == "create":
            self.made.add(args[2])
        elif args[:2] == ["network", "rm"]:
            self.made.discard(args[2])
        elif args[0] == "run" and "-d" in args:
            self.next_port += 1
            self.containers[args[args.index("--name") + 1]] = self.next_port
        elif args[0] == "port":
            return 0, f"127.0.0.1:{self.containers[args[1]]}\n", None
        elif args[0] == "inspect":
            return 0, "false\n" if args[-1] in self.dies or args[-1] not in self.containers else "true\n", None
        elif args[0] == "logs":
            return 0, f"output of {args[-1]}\n", None
        elif args[0] == "rm":
            self.containers.pop(args[-1], None)
        elif args[0] == "ps":
            return 0, "\n".join(self.containers) + "\n", None

        return 0, "", None

    def started(self, service=None):
        runs = [call for call in self.calls if call[0] == "run" and "-d" in call]

        return next(call for call in runs if service is None or call[call.index("--name") + 1].endswith(f"-{service}"))


async def up(port):
    return True


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(dev_server, "SERVERS", {})
    monkeypatch.setattr(sandbox_tools, "_ready", set())
    monkeypatch.delenv("SERVICE_IMAGES", raising=False)
    monkeypatch.delenv("SERVER_LIFETIME_SECONDS", raising=False)

    return tmp_path


def start(project, docker, **given):
    options = {"command": "npm run dev", "port": 5173, "name": "web", **given}

    return asyncio.run(dev_server.start(project, options.pop("command"), options.pop("port"), runner=docker, probe=up, **options))


def test_a_frontend_an_api_and_a_database_run_together_and_reach_each_other_by_name(project):
    docker = Docker()

    async def scenario():
        said = [
            await dev_server.start(project, "", 5432, runner=docker, probe=up, name="db", image="postgres:16", env=["POSTGRES_PASSWORD=dev"]),
            await dev_server.start(project, "uvicorn main:app --host 0.0.0.0 --port 8000", 8000, runner=docker, probe=up, name="api", env=["DATABASE_URL=postgresql://postgres:dev@db:5432/postgres"]),
            await dev_server.start(project, "npm run dev -- --host 0.0.0.0", 5173, runner=docker, probe=up, name="web"),
        ]
        await asyncio.sleep(0)

        return said

    said = asyncio.run(scenario())
    network = sandbox_tools.network_name(project)
    db, api, web = docker.started("db"), docker.started("api"), docker.started("web")

    assert len(docker.containers) == 3 and sorted(dev_server.running(project)) == ["api", "db", "web"]  # all three are up at once
    assert said[2].startswith("The server web is up on port 5173 inside the sandbox. Your other servers and your commands with network true reach it at web:5173. Also running: db, api.")
    assert "It stays up for 240 minutes unless you stop it." in said[2]

    for call, alias in ((db, "db"), (api, "api"), (web, "web")):
        assert call[call.index("--network") + 1: call.index("--network") + 4] == [network, "--network-alias", alias]
        assert call[call.index("-p") + 1].startswith("127.0.0.1::")  # published to this machine only

    assert "DATABASE_URL=postgresql://postgres:dev@db:5432/postgres" in api and f"type=volume,source={sandbox_tools.env_volume(project)},target=/env" in api
    assert api[-1].startswith("[ -x /env/venv/bin/python ]") and "exec timeout 14400 sh -c" in api[-1]


def test_a_ready_made_service_is_given_nothing_from_this_machine(project):
    docker = Docker()
    start(project, docker, name="db", command="", port=5432, image="postgres:16", env=["POSTGRES_PASSWORD=dev"])
    call = docker.started("db")

    assert call[-1] == "postgres:16" and "POSTGRES_PASSWORD=dev" in call and "--mount" not in call and "-v" not in call
    assert call[call.index("--memory") + 1] == "2g" and "no-new-privileges" in call


@pytest.mark.parametrize("given, words", [
    ({"image": "evil/miner:latest", "command": ""}, "Only these ready-made services can be started: postgres, mysql, mariadb, redis, mongo"),
    ({"image": "postgres:16; rm -rf /", "command": ""}, "Only these ready-made services"),
    ({"name": "My Server"}, "Give the server a short name"),
    ({"command": ""}, "Give the command that starts the server"),
    ({"port": 80}, "The port must be between 1024 and 65535"),
    ({"env": ["NOT A SETTING"]}, "Give each setting as NAME=value"),
])
def test_what_cannot_be_started_is_refused_before_docker_is_touched(project, given, words):
    docker = Docker()

    with pytest.raises(ValueError, match=words):
        start(project, docker, **given)

    assert docker.calls == []


def test_the_services_allowed_can_be_set_in_the_settings_file(project, monkeypatch):
    monkeypatch.setenv("SERVICE_IMAGES", "postgres, opensearchproject/opensearch")
    docker = Docker()

    assert "is up on port 9200" in start(project, docker, name="search", command="", port=9200, image="opensearchproject/opensearch:2")

    with pytest.raises(ValueError, match="Only these ready-made services can be started: postgres, opensearchproject/opensearch"):
        start(project, docker, name="cache", command="", port=6379, image="redis:7")


def test_starting_a_server_with_a_name_in_use_replaces_only_that_one(project):
    docker = Docker()
    start(project, docker, name="api", command="python old.py", port=8000)
    start(project, docker, name="web")
    start(project, docker, name="api", command="python new.py", port=8000)

    assert sorted(dev_server.running(project)) == ["api", "web"] and dev_server.running(project)["api"].command == "python new.py"
    assert len(docker.containers) == 2


def test_logs_and_looking_name_the_server_when_there_is_more_than_one(project):
    docker = Docker()
    start(project, docker, name="api", command="python app.py", port=8000)

    assert asyncio.run(dev_server.logs(project, 10, docker)).startswith("The server api is running. Latest output:\noutput of agent-server-")  # the only one needs no name

    start(project, docker, name="web")
    seen = []

    async def shoot(url, whole, local_port=None, width=None):
        seen.append((url, local_port))

        return b"png", url, "Home"

    assert asyncio.run(dev_server.logs(project, 10, docker, name="web")).startswith("The server web is running.")

    with pytest.raises(RuntimeError, match="Say which server. Running now: api, web."):
        asyncio.run(dev_server.logs(project, 10, docker))

    with pytest.raises(RuntimeError, match="No server is called db. Running now: api, web."):
        dev_server.current(project, "db")

    asyncio.run(dev_server.look(project, "/settings", False, shoot=shoot, server="web"))
    port = dev_server.running(project)["web"].host_port

    assert seen == [(f"http://127.0.0.1:{port}/settings", port)]


def test_one_server_can_be_stopped_or_all_of_them_with_their_network(project):
    docker = Docker()
    start(project, docker, name="api", command="python app.py", port=8000)
    start(project, docker, name="web")
    network = sandbox_tools.network_name(project)

    assert asyncio.run(dev_server.stop(project, "api", docker)) == ["api"] and list(dev_server.running(project)) == ["web"] and network in docker.made
    assert asyncio.run(dev_server.stop(project, None, docker)) == ["web"] and dev_server.running(project) == {} and docker.containers == {} and network not in docker.made

    with pytest.raises(RuntimeError, match="No server is running"):
        dev_server.current(project)


def test_a_server_that_stops_before_it_is_ready_is_reported_with_its_output(project):
    docker = Docker()
    docker.dies.add(dev_server.container_name(project, "api"))

    assert start(project, docker, name="api", command="python broken.py", port=8000) == f"The server stopped before it was ready. Its output:\noutput of {dev_server.container_name(project, 'api')}"
    assert dev_server.running(project) == {}


def test_a_project_can_only_have_so_many_servers(project, monkeypatch):
    monkeypatch.setattr(dev_server, "MOST_SERVERS", 2)
    docker = Docker()
    start(project, docker, name="a")
    start(project, docker, name="b")

    with pytest.raises(ValueError, match="A project can have 2 servers running at once"):
        start(project, docker, name="c")


def test_how_long_servers_stay_up_can_be_set(project, monkeypatch):
    monkeypatch.setenv("SERVER_LIFETIME_SECONDS", "600")
    docker = Docker()

    assert "It stays up for 10 minutes" in start(project, docker) and "exec timeout 600 sh -c" in docker.started("web")[-1]


def test_a_ready_made_service_is_stopped_when_its_time_is_up(project, monkeypatch):
    docker = Docker()
    monkeypatch.setattr(dev_server, "lifetime", lambda: 0.01)

    async def scenario():
        await dev_server.start(project, "", 6379, runner=docker, probe=up, name="cache", image="redis:7")
        await asyncio.sleep(0.1)

    asyncio.run(scenario())

    assert dev_server.running(project) == {} and docker.containers == {}


def test_servers_left_by_an_earlier_process_are_removed_at_startup(project):
    docker = Docker()
    start(project, docker, name="api", command="python app.py", port=8000)
    start(project, docker, name="web")

    assert dev_server.sweep(docker) == 2 and docker.containers == {}


def test_the_tools_ask_for_everything_they_need():
    tools = {tool.name: tool for tool in (dev_server.start_server_tool("."), dev_server.server_logs_tool("."), dev_server.stop_server_tool("."), dev_server.screenshot_app_tool("."))}

    assert tools["start_server"].parameters["required"] == ["name", "command", "port", "image", "env"] and tools["start_server"].needs_approval is True
    assert tools["server_logs"].parameters["required"] == ["name", "lines"] and tools["stop_server"].parameters["required"] == ["name"]
    assert tools["screenshot_app"].parameters["required"] == ["server", "path", "full_page", "width"]
    assert "postgres:16" in tools["start_server"].description and "by its name and port" in tools["start_server"].description
