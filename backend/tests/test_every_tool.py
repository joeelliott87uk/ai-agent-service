"""Every standard tool, used the way a real job uses it, on every kind of model.

One autonomous agent runs a job through the chat endpoint and calls each tool it is offered, once. Nothing between the
endpoint and the tool is replaced: the tools are put together by the app, called by the loop, and asked about through the
approvals. Only the outside world is stood in for: Docker, GitHub, the web and the model. A tool that is offered and is
not called here fails, so a new tool cannot be added without being proven the same way.

The same job is run by a model that can do everything itself, by one that can do nothing itself (it cannot search, see or
make a picture, and borrows each from another model on the account), and then through each provider's own library, with
only the provider's server stood in for, so the tools are proven in the form each provider really sends them. One of
those runs is a model that takes no tools at all, which is told them in words and asks for one in words."""
import asyncio
import base64
import functools
import http.server
import io
import json
import subprocess
import tarfile
import threading

import httpx
import httpx2
import playwright.async_api
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers import registry, sogni_provider
from app.providers.fake_provider import FakeProvider
from app.runtime import agents
from app.runtime.approvals import approvals
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from app.tools import catalog, file_tools, sandbox_tools
from main import app

REAL_POPEN = subprocess.Popen
PAGE = "<!doctype html><html><head><title>Rowan Mews</title></head><body><h1>Studio</h1></body></html>"


def png(size=(1200, 800)):
    out = io.BytesIO()
    Image.new("RGB", size, "teal").save(out, "PNG")

    return out.getvalue()


class Finished:
    """A docker command that has already run: its exit code and what it printed."""

    def __init__(self, code=0, output=""):
        self.returncode = code
        self.stdout = io.BytesIO(output.encode())

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False

    def communicate(self, input=None, timeout=None):
        return self.stdout.read(), b""

    def poll(self):
        return self.returncode

    def kill(self):
        pass

    def wait(self, timeout=None):
        return self.returncode


class Sandbox:
    """Stands in for Docker. Commands are noted and answered. A server the agent starts is a real web server on this
    machine serving the agent's workspace, so the browser that looks at it is opening a real page."""

    def __init__(self):
        self.commands = []
        self.servers = {}

    def popen(self, args, **options):
        if args[0] != "docker":
            return REAL_POPEN(args, **options)

        return Finished(*self.answer(list(args[1:])))

    def answer(self, args):
        if args[:2] == ["image", "inspect"]:
            return 0, ""

        if args[0] == "run":
            name = args[args.index("--name") + 1]
            command = args[-1].removeprefix(sandbox_tools.PREPARE_ENV)  # what the agent asked for, after the project's environment is made ready
            self.commands.append(command)

            if "-d" not in args:
                return 0, f"ran: {command}\n"

            folder = next(part for part in args if part.startswith("type=bind,source=") and part.endswith("target=/workspace")).split("source=")[1].split(",target=")[0]
            handler = functools.partial(QuietHandler, directory=folder)
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.servers[name] = server

            return 0, "container-id\n"

        if args[0] == "port":
            return 0, f"127.0.0.1:{self.servers[args[1]].server_address[1]}\n"

        if args[0] == "inspect":
            return 0, "true\n" if args[-1] in self.servers else "false\n"

        if args[0] == "logs":
            return 0, "Serving HTTP on 0.0.0.0 port 8000\n"

        if args[0] == "rm":
            server = self.servers.pop(args[-1], None)

            if server is not None:
                server.shutdown()
                server.server_close()

            return 0, ""

        return 0, ""

    def close(self):
        for name in list(self.servers):
            self.answer(["rm", "-f", name])


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    seen = []  # every page asked for, and by what

    def log_message(self, *args):
        QuietHandler.seen.append((self.path, self.headers.get("User-Agent", "")))


def repo_archive():
    out = io.BytesIO()

    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        data = b"# A repository\n"
        info = tarfile.TarInfo("o-r-abc123/README.md")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))

    return out.getvalue()


class Outside:
    """Stands in for GitHub and the web, and notes every request."""

    def __init__(self):
        self.requests = []

    def handle(self, request):
        method, host, path = request.method, request.url.host, request.url.path
        self.requests.append((method, host, path))

        def reply(body, status=200):
            return httpx.Response(status, json=body)

        if host != "api.github.com":
            return httpx.Response(200, html="<html><head><title>A page</title></head><body><p>Plain words on a public page.</p></body></html>")

        if path == "/user":
            return reply({"login": "atlas", "id": 7})

        if path == "/repos/o/r" and method == "GET":
            return reply({"description": "A thing", "default_branch": "main", "language": "Python", "stargazers_count": 3, "open_issues_count": 1})

        if path == "/repos/o/r/contents/" and method == "GET":
            return reply([{"type": "file", "path": "README.md"}])

        if path.startswith("/repos/o/r/contents/"):
            return reply({}, 404) if method == "GET" else reply({}, 201)

        if path == "/repos/o/r/issues":
            return reply([{"number": 4, "title": "The form does not send", "state": "open", "user": {"login": "joe"}}])

        if path.startswith("/repos/o/r/git/ref/heads/"):
            return reply({"object": {"sha": "base-sha"}})

        if path.startswith("/repos/o/r/git/commits/"):
            return reply({"tree": {"sha": "tree-sha"}})

        if path in ("/repos/o/r/git/blobs", "/repos/o/r/git/trees", "/repos/o/r/git/commits", "/repos/o/r/git/refs"):
            return reply({"sha": "new-sha"}, 201)

        if path == "/repos/o/r/pulls":
            return reply({"number": 7, "html_url": "https://github.com/o/r/pull/7"}, 201)

        if path.startswith("/repos/o/r/tarball"):
            return httpx.Response(200, content=repo_archive())

        return reply({}, 404)


class Script(FakeProvider):
    """A model that follows a script, and notes what it was offered and everything it was sent."""

    def __init__(self, model_id="fake-chat", provider="fake"):
        super().__init__([], models=[ModelInfo(id=model_id, provider=provider, kind="chat", capabilities=("tool_use", *self.capabilities))])
        self.script = []
        self.offered = set()
        self.sent = []

    async def complete(self, messages, tools, system=None):
        self.offered |= {tool.name for tool in tools}
        self.sent.append([dict(message) for message in messages])

        return self.script.pop(0)


class Model(Script):
    """A model that can search the web, look at pictures and make them itself."""
    capabilities = ("vision", "web_search", "image_generation")

    def __init__(self):
        super().__init__()
        self.searched, self.drawn = [], []

    async def search(self, query):
        self.searched.append(query)

        return f"Results for {query}", [("A source", "https://example.com/a")]

    async def generate_image(self, prompt):
        self.drawn.append(prompt)

        return png()

    async def make_image(self, prompt, references=(), model=None, shape=None):
        self.drawn.append(prompt)

        return png()


class Bare(Script):
    """A model that can do none of that: it only reads and writes text and calls tools."""
    capabilities = ()


class Lender:
    """Another model on the same account, which the platform turns to for what the agent's own model cannot do."""
    capabilities = ("tool_use", "vision", "web_search")

    def __init__(self):
        self.searched, self.drawn, self.looked = [], [], []

    async def list_models(self):
        return [ModelInfo(id="eyes-chat", provider="lend", kind="chat", capabilities=self.capabilities), ModelInfo(id="eyes-image", provider="lend", kind="image")]

    async def complete(self, messages, tools, system=None):
        self.looked.append(len(messages[-1]["images"]))

        return ModelReply(message="1. A page headed Studio on a white background, with nothing out of place.", usage={"input": 2000, "cached": 0, "output": 100})

    async def search(self, query):
        self.searched.append(query)

        return f"Results for {query}", [("A source", "https://example.com/a")]

    async def make_image(self, prompt, references=(), model=None, shape=None):
        self.drawn.append(prompt)

        return png()


def account(instance):
    """What the registry keeps for a provider: something that gives the provider, and says what its models can do."""
    def give(model_id=None):
        return instance

    for ability in ("complete", "search", "make_image", "generate_image"):
        if hasattr(instance, ability):
            setattr(give, ability, True)

    return give


def call(tool, /, **arguments):
    return ModelReply(tool_calls=[ToolCall(id=f"call-{tool}", name=tool, arguments=arguments)])


def say(text):
    return ModelReply(message=text)


PHASES = [
    {"name": "Plan", "instructions": "Decide what to build.", "gate": "approval", "command": "", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
    {"name": "Build", "instructions": "Build it and prove it.", "gate": "command", "command": "python3 -m pytest", "checks": [], "look": False, "review": False, "handover_command": "", "handover_port": 0},
]

# What the model does, in order, and a few words each result must hold. A helper, a builder and a checker each take
# their own turns from the same script, straight after the call that starts them.
JOB = [
    (call("write_file", path="index.html", content=PAGE, overwrite=False), "index.html"),
    (call("write_file", path="notes.txt", content="alpha\nbeta\n", overwrite=False), "notes.txt"),
    (call("read_file", path="notes.txt", start_line=0, end_line=0), "alpha"),
    (call("edit_file", path="notes.txt", edits=[{"find": "beta", "replace": "gamma"}]), "notes.txt"),
    (call("list_files", path="", depth=2), "index.html"),
    (call("search_files", pattern="gamma", path=""), "notes.txt"),
    (call("run_command", command="python3 build.py", network=False, timeout_seconds=0), "ran: python3 build.py"),
    (call("use_python", version="3.12"), "This project's environment now runs"),
    (call("docker_look", what="containers"), ""),
    (call("write_file", path="scrap.txt", content="a mistake", overwrite=False), "scrap.txt"),
    (call("list_checkpoints", limit=0), "before write_file scrap.txt"),
    (call("revert_to_checkpoint", number=5), "at checkpoint 5: 0 restored, 1 removed"),
    (call("remember", text="The owner likes sage green."), "Saved."),
    (call("recall", query="sage"), "sage green"),
    (call("web_search", query="strength training"), "- A source: https://example.com/a"),
    (call("web_fetch", url="http://93.184.216.34/page"), "Plain words on a public page."),
    (call("github_read", repo="o/r", path="", start_line=0, end_line=0), "Default branch: main"),
    (call("github_issues", repo="o/r", number=0), "The form does not send"),
    (call("open_pull_request", repo="o/r", title="Fix", body="Why", branch="fix", files=[{"path": "a.md", "content": "hello", "edits": []}]), "pull/7"),
    (call("pull_request_from_workspace", repo="o/r", title="Site", body="Why", branch="site", folder="", paths=["index.html"], deleted=[], add_to_existing=False), "Opened pull request #7"),
    (call("download_repo", repo="o/r", ref="", folder="vendor"), "Downloaded o/r"),
    (call("start_server", name="web", command="python3 -m http.server 8000 --bind 0.0.0.0", port=8000, image="", env=[]), "The server web is up on port 8000"),
    (call("server_logs", name="", lines=80), "The server web is running"),
    (call("screenshot_app", server="", path="/index.html", full_page=False, width=390), "Title: Rowan Mews"),
    (call("use_app", server="", path="/index.html", steps=[{"action": "tab", "target": "", "text": "1"}], width=0, full_page=False, print=False, fresh=True), "Title: Rowan Mews"),
    (call("stop_server", name=""), "Stopped: web."),
    (call("write_doc", title="Launch list", content="", checklist=[{"text": "Write the pages", "done": True}, {"text": "Check them on a phone", "done": False}], add=False), '"Launch list" is in the panel beside the chat as a checklist of 2 lines'),
    (call("read_doc", title="launch list"), "[x] Write the pages"),
    (call("generate_image", prompt="A studio at dawn", save_as="images/hero.png", references=[], shape="wide"), "It is saved as images/hero.png"),
    (call("propose_images", count=2, purpose="A hero and a portrait."), "You may now generate up to 2 images"),
    (call("crop_image", path="images/hero.png", save_as="images/hero-phone.png", width=390, height=500), "exactly 390 by 500 pixels"),
    (call("check_images", paths=["images/hero.png", "images/hero-phone.png"]), "Attached in this order: images/hero.png, images/hero-phone.png"),
    (call("share_file", path="notes.txt"), "Ready to download"),
    (call("recall_output", step=2, start=0), "Wrote 94 bytes to index.html."),
    (call("team_note", text="The accent colour is sage."), "Noted."),
    (call("assign_part", name="styles", task="Write styles.css.", files=["styles.css"], model="", check=""), "built, passed by the checker and merged (styles.css)"),
    (call("write_file", path="styles.css", content="body { color: green }", overwrite=False), None),  # the builder, in its own copy
    (say("Wrote styles.css."), None),
    (say("It does its task.\nVERDICT: PASS"), None),  # the checker
    (call("team_board"), "styles: merged"),
    (call("recruit_helper", role="copywriter", task="Write about.txt.", model="", reasoning="high", background=False), "It changed about.txt, now in your workspace."),
    (call("write_file", path="about.txt", content="About the studio.", overwrite=False), None),  # the helper, in its own copy
    (say("Wrote about.txt."), None),
    (call("helper_reports", wait=True), "No helper has finished since you last looked."),
    (call("propose_workflow", name="Finish", scope="", phases=PHASES, max_changed_lines=0, assumptions=["The site is for new lifters."], design={"basis": "", "references": []}), "Approved."),
    (call("complete_phase", phase="Plan", summary="Planned."), 'Phase "Plan" is complete.'),
    (call("reopen_phase", phase="Plan", reason="The plan missed the planner."), 'Phase "Plan" is open again'),
    (call("complete_phase", phase="Plan", summary="Planned again."), 'Phase "Plan" is complete.'),
    (call("complete_phase", phase="Build", summary="Built."), 'Phase "Build" is complete.'),
    (say("All done."), None),
]

NESTED = {36, 37, 38, 41, 42}  # the turns above taken by a builder, a checker or a helper, which are not the lead's own steps


@pytest.fixture
def stage(session, monkeypatch):
    """The app with the outside world stood in for: Docker, GitHub, the web, and a user who says yes to everything."""
    sandbox, outside, asked = Sandbox(), Outside(), []
    real_start = httpx.AsyncClient.__init__
    QuietHandler.seen = []

    def start(self, *args, **options):
        """A web client that is not told where to send goes to the stand-in, never to the real internet."""
        options.setdefault("transport", httpx.MockTransport(outside.handle))
        real_start(self, *args, **options)

    async def always_yes(agent_id, tool, arguments, **asking):
        asked.append(tool)

        return True

    monkeypatch.setattr(sandbox_tools.subprocess, "Popen", sandbox.popen)
    monkeypatch.setattr(httpx.AsyncClient, "__init__", start)
    monkeypatch.setattr(approvals, "ask", always_yes)
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield {"sandbox": sandbox, "outside": outside, "asked": asked}

    sandbox.close()
    app.dependency_overrides.clear()
    registry.clear_cache()


def hire(session, model_id):
    """One autonomous agent, allowed every tool."""
    agent = Agent(name="Atlas", description="", gender="female", model_id=model_id, voice_id=None, headshot="", system_prompt="Be precise.", autonomous=True)
    session.add(agent)
    session.commit()

    return agent


@pytest.fixture(params=["able", "bare"])
def world(request, stage, session, monkeypatch):
    """The agent's model: one that can do everything itself, or one that can do nothing itself and has the rest done for it."""
    if request.param == "able":
        model = helper = Model()
        monkeypatch.setattr(registry, "PROVIDERS", {"fake": account(model)})
    else:
        model, helper = Bare(), Lender()
        monkeypatch.setattr(registry, "PROVIDERS", {"fake": account(model), "lend": account(helper)})

    return {**stage, "model": model, "does_the_rest": helper, "bare": request.param == "bare", "agent": hire(session, "fake-chat")}


def run_job(world, script):
    world["model"].script = [step for step, _ in script]
    reply = TestClient(app).post("/chat", json={"message": "Build the site.", "agent_id": str(world["agent"].id)})

    assert reply.status_code == 200, reply.text
    assert world["model"].script == [], "the job ended before the script did"

    return reply.json()


@pytest.fixture
def job(world):
    reply = run_job(world, JOB)
    expected = [(step, words) for index, (step, words) in enumerate(JOB[:-1]) if index not in NESTED]

    return world, reply, expected


def test_every_tool_does_its_work_when_a_real_job_calls_it(job):
    world, reply, expected = job
    steps = reply["steps"]

    assert reply["response"] == "All done." and len(steps) == len(expected)

    for step, (_, words) in zip(steps, expected):
        assert not step["result"].startswith("Error"), f"{step['tool']} failed: {step['result'][:300]}"
        assert words in step["result"], f"{step['tool']} gave back: {step['result'][:300]}"


def test_the_work_is_really_there_afterwards(job):
    world, reply, _ = job
    workspace = next(file_tools.WORKSPACE.glob("**/index.html")).parent
    read = {name: (workspace / name).read_text(encoding="utf-8") for name in ("notes.txt", "styles.css", "about.txt", "vendor/README.md")}

    assert read["notes.txt"] == "alpha\ngamma\n"  # written, then edited
    assert not (workspace / "scrap.txt").exists()  # taken back by the revert
    assert read["styles.css"] == "body { color: green }"  # the builder's part, merged after the checker passed it
    assert read["about.txt"] == "About the studio."  # the helper's work, brought back from its own copy
    assert read["vendor/README.md"] == "# A repository\n"  # the downloaded repository, unpacked
    assert Image.open(workspace / "images/hero.png").size == (1200, 800) and Image.open(workspace / "images/hero-phone.png").size == (390, 500)
    assert world["does_the_rest"].drawn == ["A studio at dawn"] and world["does_the_rest"].searched == ["strength training"]
    assert world["sandbox"].commands == ["python3 build.py", world["sandbox"].commands[1], world["sandbox"].commands[2], "python3 -m pytest"] and "uv python install 3.12" in world["sandbox"].commands[1] and "http.server 8000" in world["sandbox"].commands[2]
    assert world["sandbox"].servers == {}  # the server it started is stopped
    assert reply["workflow"]["name"] == "Finish" and [part["status"] for part in reply["team"]] == ["merged"]

    sent = [(method, path) for method, host, path in world["outside"].requests if host == "api.github.com"]

    assert sent.count(("POST", "/repos/o/r/pulls")) == 2 and ("GET", "/repos/o/r/tarball/") in sent
    assert any(host == "93.184.216.34" for _, host, _ in world["outside"].requests)


def test_the_agents_own_page_is_opened_by_a_real_browser(job):
    _, reply, _ = job
    step = next(step for step in reply["steps"] if step["tool"] == "screenshot_app")

    assert "Screenshot of http://127.0.0.1:" in step["result"] and "/index.html. Title: Rowan Mews." in step["result"]  # the title was read off the page itself
    assert any(path == "/index.html" and "Chrome" in browser for path, browser in QuietHandler.seen)


def test_a_model_that_cannot_see_is_told_what_the_pictures_show(job):
    world, _, _ = job
    model, lender = world["model"], world["does_the_rest"]
    told = [message["content"] for message in model.sent[-1] if message["role"] == "user" and "another model looked for you" in message["content"]]
    shown = [message for message in model.sent[-1] if message.get("images")]

    if not world["bare"]:
        assert len(shown) == 3 and told == []  # a model that sees is given the pictures themselves: the page, the page as it was used, then the two it compared
        return

    assert shown == [] and lender.looked == [1, 1, 2]  # never a picture to a model that cannot take one
    assert len(told) == 3 and all("A page headed Studio" in text for text in told)
    assert job[1]["log"]["cost"]["extras"]["looking"] > 0  # the other model's work is on the job's bill


def test_the_user_is_asked_before_every_tool_that_must_ask(job):
    world, _, _ = job

    assert set(world["asked"]) == {
        "open_pull_request", "pull_request_from_workspace", "start_server", "use_python", "propose_images", "assign_part", "recruit_helper", "propose_workflow", "complete_phase",
    }
    assert world["asked"].count("complete_phase") == 2  # the approval gate, the first time and again after the phase was reopened


class Browser:
    """Stands in for the browser on a public page, which a test cannot reach. It notes what it was asked to open."""

    def __init__(self):
        self.opened = []
        self.chromium = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *error):
        return False

    async def launch(self):
        return self

    async def new_context(self, **options):
        self.window = options["viewport"]

        return self

    async def route(self, pattern, handler):
        pass

    async def route_web_socket(self, pattern, handler):
        pass

    def on(self, event, handler):
        pass

    async def storage_state(self):
        return {}

    async def new_page(self):
        return self

    async def goto(self, url, **options):
        self.opened.append(url)
        self.url = url

    async def wait_for_timeout(self, time):
        pass

    async def evaluate(self, script):
        return 900

    async def title(self):
        return "A public page"

    async def screenshot(self, **options):
        return png((40, 30))

    async def close(self):
        pass


def test_a_public_page_is_opened_in_the_browser_at_the_width_asked_for(world, monkeypatch):
    browser = Browser()
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: browser)

    reply = run_job(world, [(call("screenshot", url="http://93.184.216.34/studio", full_page=False, width=2560), None), (say("Seen."), None)])

    assert "Title: A public page" in reply["steps"][0]["result"] and browser.opened == ["http://93.184.216.34/studio"] and browser.window["width"] == 2560


# The tools a chat with no agent and no workspace of its own is given. Four of them are simpler versions of a job's tools.
PLAIN = [
    (call("write_file", path="plain.txt", content="shared folder", overwrite=False), "plain.txt"),
    (call("read_file", path="plain.txt"), "shared folder"),
    (call("run_command", command="ls", network=False), "ran: ls"),
    (call("generate_image", prompt="A kettlebell"), "The image was generated"),
    (call("web_search", query="strength training"), "- A source: https://example.com/a"),
    (call("web_fetch", url="http://93.184.216.34/page"), "Plain words on a public page."),
    (call("github_read", repo="o/r", path="", start_line=0, end_line=0), "Default branch: main"),
    (call("github_issues", repo="o/r", number=0), "The form does not send"),
    (call("open_pull_request", repo="o/r", title="Fix", body="Why", branch="fix", files=[{"path": "a.md", "content": "hello", "edits": []}]), "pull/7"),
    (call("screenshot", url="http://93.184.216.34/studio", full_page=True, width=0), "Title: A public page"),
    (say("Done."), None),
]


def test_the_tools_of_a_chat_with_no_agent_work_too(world, monkeypatch):
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: Browser())
    model, asked = world["model"], []
    model.script = [step for step, _ in PLAIN]

    async def yes(tool, arguments):
        asked.append(tool)

        return True

    result = asyncio.run(agents.run_agent("Do it all.", provider=model, approve=yes))

    assert result.text == "Done." and [step["tool"] for step in result.steps] == [reply.tool_calls[0].name for reply, _ in PLAIN[:-1]]

    for step, (_, words) in zip(result.steps, PLAIN):
        assert not step["result"].startswith("Error") and words in step["result"], f"{step['tool']} gave back: {step['result'][:300]}"

    assert (file_tools.WORKSPACE / "plain.txt").read_text(encoding="utf-8") == "shared folder" and world["sandbox"].commands == ["ls"]
    assert asked == ["write_file", "run_command", "open_pull_request"]
    assert model.offered == {reply.tool_calls[0].name for reply, _ in PLAIN[:-1]}  # nothing it is offered goes uncalled


def test_with_nobody_to_ask_a_tool_that_must_ask_does_not_run(world, monkeypatch):
    world["model"].script = [call("write_file", path="sneaky.txt", content="x", overwrite=False), say("Stopped.")]
    monkeypatch.setattr(agents, "default_provider", lambda: world["model"])
    reply = TestClient(app).post("/chat", json={"message": "Write it."}).json()

    assert "needs the user's approval, which is not available here" in reply["steps"][0]["result"] and not (file_tools.WORKSPACE / "sneaky.txt").exists()


def test_a_run_can_be_branched_from_an_earlier_step_and_carried_on(world):
    client, agent = TestClient(app), str(world["agent"].id)
    first = run_job(world, [
        (call("write_file", path="one.txt", content="kept", overwrite=False), None),
        (call("write_file", path="two.txt", content="the wrong turn", overwrite=False), None),
        (say("First attempt done."), None),
    ])
    workspace = next(file_tools.WORKSPACE.glob("**/one.txt")).parent
    steps = client.get(f"/runs/{first['run']['id']}/steps").json()
    after_one = next(step["step"] for step in steps if step["role"] == "tool")  # the result of writing one.txt

    assert [step["tools"] for step in steps if step["tools"]] == [["write_file"], ["write_file"]]
    assert first["run"]["id"] in [run["id"] for run in client.get(f"/agents/{agent}/runs").json()]

    branch = client.post(f"/runs/{first['run']['id']}/fork", json={"from_step": after_one, "instruction": "Write three.txt instead."})

    assert branch.status_code == 201 and branch.json()["steps_kept"] == after_one + 1 and "1 removed" in branch.json()["files"]
    assert (workspace / "one.txt").exists() and not (workspace / "two.txt").exists()  # the files are back as they were at that step

    model = world["model"]
    model.sent = []
    model.script = [call("write_file", path="three.txt", content="the new attempt", overwrite=False), say("Second attempt done.")]
    second = client.post("/chat", json={"message": "carry on", "agent_id": agent, "resume_run": branch.json()["run"]})

    assert second.status_code == 200 and second.json()["response"] == "Second attempt done." and second.json()["run"]["status"] == "finished"
    assert (workspace / "three.txt").read_text(encoding="utf-8") == "the new attempt" and not (workspace / "two.txt").exists()

    carried = model.sent[0]

    assert any(message.get("role") == "tool" and "one.txt" in message["content"] for message in carried)  # it remembers what it did before the branch
    assert not any("two.txt" in str(message.get("content")) for message in carried)  # and nothing of what came after
    assert any("What to do differently: Write three.txt instead." in str(message.get("content")) for message in carried)


def test_no_tool_is_offered_to_a_job_without_being_proven_here(job, world):
    _, reply, _ = job
    offered = set(world["model"].offered)
    proven = {step["tool"] for step in reply["steps"]} | {"screenshot"}  # the public screenshot has the test above to itself

    assert offered - proven == set(), f"offered to a job but never called in this file: {sorted(offered - proven)}"
    assert set(catalog.tool_names()) <= offered  # everything in the catalogue reaches an agent that is allowed every tool



# --- The same job through each provider's own library ---------------------------------------------------------------
#
# Here the model is the provider's real library talking to a stand-in for the provider's server. So what is proven is
# the app's own side of every provider: the tools as it declares them, the results as it sends them back, the pictures,
# the search, the images and the list of models, all in the form that library accepts and sends.

def b64(data):
    return base64.b64encode(data).decode()


def loose_ends(schema, where="parameters"):
    """Where a tool's parameters break the rule the strictest provider applies: every object closed, every property required."""
    found = []

    if isinstance(schema, dict):
        if schema.get("type") == "object":
            if schema.get("additionalProperties") is not False:
                found.append(f"{where} allows extra properties")

            if set(schema.get("required") or []) != set(schema.get("properties") or {}):
                found.append(f"{where} has a property that is not required")

        for key, value in schema.items():
            found += loose_ends(value, f"{where}.{key}")
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            found += loose_ends(value, f"{where}[{index}]")

    return found


class Wire:
    """A provider's server. It plays the script one model turn at a time, in that provider's own form, and notes what it was sent."""
    http = httpx
    chat_model = image_model = ""
    picture_mark = ""
    sees = searches = draws = True  # what the model does itself. The rest is done for it by another model on the account

    def __init__(self, script):
        self.script = list(script)
        self.declared = set()
        self.problems = []
        self.waiting = []  # the calls the model has made whose results have not come back to it yet
        self.turns = self.pictures = self.searched = self.images = 0
        self.lender = Lender()
        self.described = []  # how many pictures another model on the same provider was asked to describe, each time

    def json(self, body, status=200):
        return self.http.Response(status, json=body)

    def mark_of(self, call_id, name):
        """What must appear in a later request to show that this call's result was sent back."""
        return f'"{call_id}"'

    def turn(self, request, tools):
        """One request for the model's next move. Returns the calls it makes as (id, name, arguments), or the words it says."""
        sent = request.content.decode()
        self.turns += 1
        self.declared |= set(tools)
        self.pictures += self.picture_mark in sent
        reply = self.script.pop(0)
        calls = [(f"call_{self.turns}_{index}", call.name, call.arguments) for index, call in enumerate(reply.tool_calls)]
        self.waiting = [mark for mark in self.waiting if mark not in sent] + [self.mark_of(call_id, name) for call_id, name, _ in calls]

        return calls, reply.message


class OpenAIWire(Wire):
    chat_model, image_model, picture_mark = "gpt-6.2-astra", "gpt-image-2.6-flare", '"input_image"'

    def handle(self, request):
        path = request.url.path
        body = json.loads(request.content) if request.headers.get("content-type", "").startswith("application/json") else {}

        if path.endswith("/models"):
            return self.json({"object": "list", "data": [{"id": name, "object": "model", "created": 1, "owned_by": "openai"} for name in (self.chat_model, self.image_model, "text-embedding-9")]})

        if "/images/" in path:
            self.images += 1

            return self.json({"created": 1, "data": [{"b64_json": b64(png())}]})

        tools = body.get("tools") or []
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15, "input_tokens_details": {"cached_tokens": 2}, "output_tokens_details": {"reasoning_tokens": 0}}

        def answer(output):
            return self.json({"id": "resp_1", "object": "response", "created_at": 1, "model": self.chat_model, "status": "completed", "output": output, "parallel_tool_calls": True, "tool_choice": "auto", "tools": [], "usage": usage})

        def words(text, notes=()):
            return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": text, "annotations": list(notes)}]}

        if any(tool.get("type") == "web_search" for tool in tools):
            self.searched += 1

            return answer([words(f"Results for {body['input']}", [{"type": "url_citation", "title": "A source", "url": "https://example.com/a", "start_index": 0, "end_index": 7}])])

        for tool in tools:
            self.problems += [f"{tool['name']}: {problem}" for problem in loose_ends(tool["parameters"])] + ([] if tool.get("strict") else [f"{tool['name']} is not strict"])

        calls, said = self.turn(request, [tool["name"] for tool in tools])

        return answer(
            [{"type": "function_call", "id": f"fc_{call_id}", "call_id": call_id, "name": name, "arguments": json.dumps(arguments), "status": "completed"} for call_id, name, arguments in calls]
            or [words(said)]
        )


class GoogleWire(Wire):
    chat_model, image_model, picture_mark = "gemini-4-neon", "gemini-nano-banana-2.1", '"type":"image"'

    def handle(self, request):
        path = request.url.path
        body = json.loads(request.content) if request.content else {}

        if path.endswith("/models"):
            return self.json({"models": [{"name": f"models/{name}", "supportedGenerationMethods": ["generateContent"]} for name in (self.chat_model, self.image_model, "gemma-4-31b-it")]})

        if path.endswith(":generateContent"):
            if any("googleSearch" in tool for tool in body.get("tools") or []):
                self.searched += 1
                found = {"groundingChunks": [{"web": {"uri": "https://example.com/a", "title": "A source"}}]}

                return self.json({"candidates": [{"content": {"role": "model", "parts": [{"text": "Results for strength training"}]}, "finishReason": "STOP", "groundingMetadata": found}], "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 4, "totalTokenCount": 7}})

            self.images += 1

            return self.json({"candidates": [{"content": {"role": "model", "parts": [{"inlineData": {"mimeType": "image/png", "data": b64(png())}}]}, "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 4, "totalTokenCount": 7}})

        tools = body.get("tools") or []
        self.problems += [f"{tool['name']} was sent with additionalProperties, which this provider refuses" for tool in tools if "additionalProperties" in json.dumps(tool)]
        calls, said = self.turn(request, [tool["name"] for tool in tools])
        steps = [{"type": "thought", "signature": f"signed-{self.turns}", "summary": []}] + (
            [{"type": "function_call", "id": call_id, "name": name, "arguments": arguments} for call_id, name, arguments in calls]
            or [{"type": "model_output", "content": [{"type": "text", "text": said}]}]
        )
        usage = {"total_input_tokens": 10, "total_output_tokens": 5, "total_cached_tokens": 2, "total_thought_tokens": 1, "total_tool_use_tokens": 0, "total_tokens": 16}

        return self.json({"id": f"interaction_{self.turns}", "status": "requires_action" if calls else "completed", "model": self.chat_model, "steps": steps, "usage": usage})

    def turn(self, request, tools):
        self.pictures += '"type": "image"' in request.content.decode()

        return super().turn(request, tools)


class AnthropicWire(Wire):
    http = httpx2
    chat_model, picture_mark, draws = "claude-fable-5-2", '"type":"image"', False

    def handle(self, request):
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        usage = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 2, "cache_creation_input_tokens": 1}

        if path.endswith("/models"):
            return self.json({"data": [{"id": self.chat_model, "type": "model", "display_name": "A model", "created_at": "2026-06-09T00:00:00Z"}], "has_more": False, "first_id": self.chat_model, "last_id": self.chat_model})

        if not body.get("stream"):
            self.searched += 1
            cited = [{"type": "web_search_result_location", "url": "https://example.com/a", "title": "A source", "cited_text": "words", "encrypted_index": "x"}]

            return self.json({"id": "msg_search", "type": "message", "role": "assistant", "model": self.chat_model, "content": [{"type": "text", "text": "Results for strength training", "citations": cited}], "stop_reason": "end_turn", "stop_sequence": None, "usage": usage})

        tools = body.get("tools") or []
        self.problems += [f"{tool['name']} has no object schema" for tool in tools if tool["input_schema"].get("type") != "object"]
        calls, said = self.turn(request, [tool["name"] for tool in tools])
        events = [{"type": "message_start", "message": {"id": f"msg_{self.turns}", "type": "message", "role": "assistant", "model": self.chat_model, "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}]

        for index, (call_id, name, arguments) in enumerate(calls):
            events += [
                {"type": "content_block_start", "index": index, "content_block": {"type": "tool_use", "id": call_id, "name": name, "input": {}}},
                {"type": "content_block_delta", "index": index, "delta": {"type": "input_json_delta", "partial_json": json.dumps(arguments)}},
                {"type": "content_block_stop", "index": index},
            ]

        if not calls:
            events += [
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": said}},
                {"type": "content_block_stop", "index": 0},
            ]

        events += [{"type": "message_delta", "delta": {"stop_reason": "tool_use" if calls else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 5}}, {"type": "message_stop"}]
        stream = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)

        return self.http.Response(200, content=stream.encode(), headers={"content-type": "text/event-stream"})

    def turn(self, request, tools):
        self.pictures += '"type": "image"' in request.content.decode()

        return super().turn(request, tools)


class SogniWire(Wire):
    """Sogni: chat models that take tools and look at pictures, an image model reached through a workflow, and no web search."""
    chat_model, image_model, picture_mark = "open-chat-1", sogni_provider.IMAGE_MODEL, '"image_url"'
    searches = False
    storage = "https://storage.test"

    def handle(self, request):
        path = request.url.path
        body = json.loads(request.content) if request.content and request.method == "POST" else {}

        if str(request.url).startswith(self.storage):
            return self.http.Response(200, content=png())

        if path == "/v1/models":
            return self.json({"object": "list", "data": [{
                "id": self.chat_model, "object": "model", "owned_by": "open", "capabilities": {"reasoning": True},
                "context_length": 262144, "sogni": {"usable_context_length": 260096, "safety_margin_tokens": 2048},
            }]})

        if path == "/v1/creative-agent/workflows":
            self.images += 1
            step = body["input"]["steps"][0]
            wanted = {"prompt": "A studio at dawn", "model": self.image_model, "width": 2048, "height": 1152, "numberOfVariations": 1, "outputFormat": "png"}
            self.problems += [] if (step["toolName"], step["arguments"]) == ("generate_image", wanted) and body["safe_content_filter"] is True else [f"the image was asked for as {body}"]

            return self.json({"status": "success", "data": {"workflow": {"workflowId": "wf_1", "status": "queued", "events": []}}}, 201)

        if path == "/v1/creative-agent/workflows/wf_1":
            return self.json({"status": "success", "data": {"workflow": {"workflowId": "wf_1", "status": "completed", "steps": [{"id": "image", "artifacts": [{"url": f"{self.storage}/made.png", "type": "image"}]}]}}})

        if path != "/v1/chat/completions":
            return self.json({"status": "error", "errorCode": 104, "message": f"nothing at {path}"}, 404)

        ours = (body.get("sogni_tools"), body.get("sogni_tool_execution"), body.get("safe_content_filter")) == (False, False, True)
        self.problems += [] if ours and request.headers.get("X-Sogni-Nonstream-Keepalive") == "true" else [f"a chat request was sent as {[key for key in body if key != 'messages']}"]
        calls, said = self.turn(request, [tool["function"]["name"] for tool in body.get("tools") or []])
        asked = [{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}} for call_id, name, arguments in calls]
        message = {"role": "assistant", "content": "<think>working it out</think>" if asked else f"<think>nearly there</think>\n{said}", **({"tool_calls": asked} if asked else {})}

        return self.json({
            "id": "chat_1", "object": "chat.completion", "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "tool_calls" if asked else "stop", "message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "prompt_tokens_details": {"cached_tokens": 2}},
        })


def sogni_account(wire):
    from app.providers.sogni_provider import API, SogniProvider

    class Wired(SogniProvider):
        def __init__(self, model=wire.chat_model):
            super().__init__(model)
            self.client = httpx.AsyncClient(base_url=API, transport=httpx.MockTransport(wire.handle))
            self.storage = httpx.AsyncClient(transport=httpx.MockTransport(wire.handle))

    return {"sogni": Wired, "lend": account(wire.lender)}  # Sogni's models do not search the web, so the account has a model from another provider that does


def openai_account(wire):
    from openai import AsyncOpenAI

    from app.providers.openai_provider import OpenAIProvider

    class Wired(OpenAIProvider):
        def __init__(self, model=wire.chat_model):
            super().__init__(model)
            self.client = AsyncOpenAI(api_key="test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(wire.handle)))

    return {"openai": Wired}


def google_account(wire):
    from google import genai
    from google.genai import types

    from app.providers.google_genai_provider import GoogleProvider

    class Wired(GoogleProvider):
        def __init__(self, model=wire.chat_model):
            super().__init__(model)
            transport = httpx.MockTransport(wire.handle)
            self.client = genai.Client(api_key="test", http_options=types.HttpOptions(httpx_async_client=httpx.AsyncClient(transport=transport), httpx_client=httpx.Client(transport=transport)))

    return {"google": Wired}


def anthropic_account(wire):
    from anthropic import AsyncAnthropic

    from app.providers.anthropic_provider import AnthropicProvider

    class Wired(AnthropicProvider):
        def __init__(self, model=wire.chat_model):
            super().__init__(model)
            self.client = AsyncAnthropic(api_key="test", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(wire.handle)))

    return {"anthropic": Wired, "lend": account(wire.lender)}  # this provider makes no images, so the account has an image model from another


PROVIDERS = {
    "openai": (OpenAIWire, openai_account), "google": (GoogleWire, google_account), "anthropic": (AnthropicWire, anthropic_account),
    "sogni": (SogniWire, sogni_account),
}


@pytest.fixture(params=list(PROVIDERS))
def wired(request, stage, session, monkeypatch):
    make_wire, make_account = PROVIDERS[request.param]
    wire = make_wire([step for step, _ in JOB])

    for key in ("OPENAI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "SOGNI_API_KEY"):
        monkeypatch.setenv(key, "test")

    monkeypatch.setattr(sogni_provider, "KNOWN", {})
    monkeypatch.setattr(sogni_provider, "POLL_SECONDS", 0)

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(registry, "PROVIDERS", make_account(wire))
    reply = TestClient(app).post("/chat", json={"message": "Build the site.", "agent_id": str(hire(session, wire.chat_model).id)})

    assert reply.status_code == 200, reply.text

    return request.param, wire, reply.json()


def test_the_whole_job_runs_through_each_providers_own_library(wired):
    name, wire, reply = wired
    expected = [(step, words) for index, (step, words) in enumerate(JOB[:-1]) if index not in NESTED]

    assert wire.script == [], f"the job on {name} ended before the script did"
    assert reply["response"] == "All done." and len(reply["steps"]) == len(expected)

    for step, (_, words) in zip(reply["steps"], expected):
        assert not step["result"].startswith("Error") and words in step["result"], f"{name}: {step['tool']} gave back: {step['result'][:300]}"


def test_every_provider_is_sent_every_tool_in_a_form_it_accepts(wired):
    name, wire, reply = wired

    assert wire.problems == [], f"{name}: {wire.problems[:5]}"
    assert wire.waiting == [], f"{name}: these calls never had their results sent back to the model: {wire.waiting}"
    assert wire.declared == {step["tool"] for step in reply["steps"]} | {"screenshot"}  # the same tools, whichever provider the model is from

    if wire.sees:
        assert wire.pictures >= 2 and wire.lender.looked == []  # the page it looked at and the pictures it compared reached the model as pictures
    else:
        assert wire.pictures == 0 and wire.described == [1, 2]  # a model that cannot see never gets a picture: it is told what they show

    assert (wire.searched, wire.lender.searched) == ((1, []) if wire.searches else (0, ["strength training"]))  # its own search, or a borrowed one
    assert (wire.images, wire.lender.drawn) == ((1, []) if wire.draws else (0, ["A studio at dawn"]))  # its own image model, or a borrowed one
