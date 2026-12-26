"""A coding tool the owner has, used as the model behind an agent: it thinks, and every tool it uses is one of this
app's, run by the same loop that runs them for any model."""
import asyncio
import json
import sys
import threading

import pytest
import uvicorn
from fastapi import FastAPI

from app.api.outside import router
from app.providers import own_tools_provider
from app.providers.own_tools_provider import OwnToolsProvider, as_one_prompt, last_words
from app.runtime import outside
from app.runtime.loop import run_loop
from app.runtime.types import Tool
from tests.test_servers import wait_for

# A stand-in for Claude Code or Codex run without its screen. It reads what it is asked, lists the tools of the server
# it was handed, uses two of them, and says what it found, the way the real ones do.
STAND_IN = '''
import json, os, sys, urllib.request
url, how = sys.argv[1], sys.argv[2]
asked = sys.stdin.read()
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def send(method, params=None, n=1):
    data = json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": params or {}}).encode()
    return json.loads(opener.open(urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=60).read())["result"]
if how == "crash":
    sys.stderr.write("not signed in")
    sys.exit(3)
names = [tool["name"] for tool in send("tools/list")["tools"]]
read = send("tools/call", {"name": "read_note", "arguments": {"name": "todo"}}, 2)["content"][0]["text"]
wrote = send("tools/call", {"name": "write_note", "arguments": {"name": "done", "text": read.upper()}}, 3)["content"][0]["text"]
key = os.environ.get("ANTHROPIC_API_KEY", "no-key")
said = f"tools={names} read={read} wrote={wrote} key={key} asked={asked[-40:]!r}"
if how == "file":
    open(sys.argv[3], "w").write(said)
else:
    print(json.dumps({"type": "result", "result": said}))
'''


@pytest.fixture
def served():
    """The two routes a tool calls, on a real port, in a loop of their own: the loop the agent's run is on too."""
    app = FastAPI()
    app.include_router(router)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    loop = asyncio.new_event_loop()
    threading.Thread(target=lambda: loop.run_until_complete(server.serve()), daemon=True).start()
    wait_for(lambda: server.started and server.servers)
    outside.BASE["address"] = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

    yield loop

    server.should_exit = True
    OwnToolsProvider.turns.clear()
    outside.by_token.clear()
    outside.BASE["address"] = ""


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    script = tmp_path / "stand_in.py"
    script.write_text(STAND_IN, encoding="utf-8")

    def use(how="json"):
        words = [str(script), "{mcp_url}", how, "{answer_file}"]
        tool = {"id": "helper", "title": "Helper", "program": sys.executable, "words": [], "asks_first": False, "own_keys": ("ANTHROPIC_API_KEY",), "headless": {"words": words, "answer": "file" if how == "file" else "json:result"}}
        monkeypatch.setattr(outside, "tools_for_everyone", lambda: [{**tool, "found": sys.executable, "said": ""}])

        return OwnToolsProvider("your-plan:helper")

    return use


def notes():
    kept = {"todo": "ship it"}
    ran = []

    def read_note(name):
        ran.append(("read", name))

        return kept.get(name, "Error: no such note")

    def write_note(name, text):
        ran.append(("write", name))
        kept[name] = text

        return f"Saved {name}."

    shape = lambda *names: {"type": "object", "properties": {name: {"type": "string"} for name in names}, "required": list(names)}

    return kept, ran, [Tool(name="read_note", description="Read a note", parameters=shape("name"), function=read_note), Tool(name="write_note", description="Write a note", parameters=shape("name", "text"), function=write_note, needs_approval=True)]


def run(loop, provider, tools, approve=None, text="Do the todo"):
    return asyncio.run_coroutine_threadsafe(run_loop(provider, [{"role": "user", "content": text}], tools, system="Be brief.", approve=approve), loop).result(60)


def test_the_tool_thinks_and_this_apps_loop_runs_every_tool_it_uses(served, stand_in, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "this-apps-own-key")
    kept, ran, tools = notes()
    asked = []

    async def approve(tool, arguments):
        asked.append((tool, arguments))

        return True

    result = run(served, stand_in(), tools, approve)

    assert ran == [("read", "todo"), ("write", "done")] and kept["done"] == "SHIP IT"
    assert asked == [("write_note", {"name": "done", "text": "SHIP IT"})]  # the same approval any model's call would get
    assert "tools=['read_note', 'write_note']" in result.text and "read=ship it" in result.text and "wrote=Saved done." in result.text
    assert "key=no-key" in result.text  # on the owner's plan: this app's paid key is never handed over
    assert "Do the todo" in result.text
    assert [step["tool"] for step in result.steps] == ["read_note", "write_note"]
    assert OwnToolsProvider.turns == {} and outside.by_token == {}


def test_a_no_from_the_owner_reaches_the_tool_as_the_answer_to_its_call(served, stand_in):
    kept, ran, tools = notes()

    async def approve(tool, arguments):
        return False

    result = run(served, stand_in(), tools, approve)

    assert ran == [("read", "todo")] and "done" not in kept
    assert "wrote=" in result.text and "Saved done." not in result.text


def test_a_tool_that_gives_its_last_words_in_a_file_is_read_from_there(served, stand_in):
    kept, ran, tools = notes()

    result = run(served, stand_in("file"), tools, lambda tool, arguments: asyncio.sleep(0, True))

    assert "read=ship it" in result.text and kept["done"] == "SHIP IT"


def test_a_tool_that_stops_without_an_answer_says_what_it_said(served, stand_in):
    with pytest.raises(Exception, match="Helper stopped without an answer. It said: not signed in"):
        run(served, stand_in("crash"), notes()[2])

    assert OwnToolsProvider.turns == {}


def test_each_tool_that_can_be_run_without_its_screen_is_offered_as_a_model(monkeypatch):
    found = [{**outside.KNOWN[0], "found": "/usr/bin/claude"}, {**outside.KNOWN[1], "found": None}, {"id": "own-x", "title": "X", "line": "x", "found": "/usr/bin/x"}]
    monkeypatch.setattr(outside, "tools_for_everyone", lambda: found)

    models = asyncio.run(OwnToolsProvider().list_models())

    assert [(model.id, model.provider, model.kind) for model in models] == [("your-plan:claude", "own-tools", "chat")]

    with pytest.raises(RuntimeError, match="codex was not found on this computer"):
        OwnToolsProvider("your-plan:codex").tool()


def test_the_real_tools_are_run_with_their_own_tools_off_and_only_this_apps_server():
    claude, codex = outside.KNOWN[0]["headless"], outside.KNOWN[1]["headless"]

    assert claude["words"][claude["words"].index("--tools") + 1] == "" and "--strict-mcp-config" in claude["words"]
    assert claude["words"][claude["words"].index("--allowedTools") + 1] == "mcp__code_window" and claude["answer"] == "json:result"
    assert codex["words"][codex["words"].index("--sandbox") + 1] == "read-only" and codex["words"][-1] == "-" and codex["system_in_prompt"] is True


def test_the_conversation_is_given_as_one_piece_of_text_with_the_latest_message_last():
    messages = [{"role": "user", "content": "Add a page"}, {"role": "assistant", "content": "Done."}, {"role": "tool", "content": "x"}, {"role": "user", "content": [{"type": "text", "text": "Now test it"}]}]

    plain = as_one_prompt(messages, "Be brief.", False)
    with_rules = as_one_prompt(messages, "Be brief.", True)

    assert plain.endswith("Now test it") and "The user said:\nAdd a page" in plain and "You said:\nDone." in plain and "Be brief." not in plain
    assert with_rules.startswith("<instructions>\nBe brief.") and as_one_prompt([], "x", True) == ""
    assert last_words({"headless": {"answer": "json:result"}}, ".", 'noise\n{"type":"result","result":" hello "}\n') == "hello"


def test_a_tool_on_the_owners_plan_costs_nothing_here_and_is_not_a_guess():
    from app.runtime import pricing

    budget = pricing.Budget("your-plan:claude")
    budget.add({"input": 100_000, "output": 50_000})

    assert pricing.ON_A_PLAN == own_tools_provider.PREFIX and budget.spent == 0 and budget.estimated is False


def test_each_model_the_owner_listed_for_a_tool_is_offered_and_the_tool_is_run_with_the_one_chosen(monkeypatch, tmp_path):
    found = [{**outside.KNOWN[0], "found": "/usr/bin/claude", "models": ["opus", "sonnet"]}, {**outside.KNOWN[1], "found": "/usr/bin/codex", "models": []}]
    monkeypatch.setattr(outside, "tools_for_everyone", lambda: found)

    models = [model.id for model in asyncio.run(OwnToolsProvider().list_models())]

    assert models == ["your-plan:claude", "your-plan:claude/opus", "your-plan:claude/sonnet", "your-plan:codex"]
    assert own_tools_provider.parts_of("your-plan:claude/opus") == ("claude", "opus") and own_tools_provider.parts_of("your-plan:codex") == ("codex", "")
    assert OwnToolsProvider("your-plan:claude/opus").tool()["id"] == "claude"
    assert outside.KNOWN[0]["headless"]["model_words"] == ["--model", "{model}"] and outside.KNOWN[1]["headless"]["model_words"] == ["-m", "{model}"]


def test_the_model_chosen_is_passed_to_the_tool(served, stand_in, monkeypatch, tmp_path):
    seen = {}
    real = own_tools_provider.subprocess.Popen

    def watched(words, **kwargs):
        seen["words"] = list(words)

        return real(words, **kwargs)

    monkeypatch.setattr(own_tools_provider.subprocess, "Popen", watched)
    provider = stand_in()
    tool = outside.tools_for_everyone()[0]
    monkeypatch.setattr(outside, "tools_for_everyone", lambda: [{**tool, "headless": {**tool["headless"], "model_words": ["--model", "{model}"]}}])
    provider.model = "your-plan:helper/big-one"

    with pytest.raises(Exception):  # the stand-in does not take the extra words, and stops: what it was started with is what matters here
        run(served, provider, notes()[2], lambda tool, arguments: asyncio.sleep(0, True))

    assert seen["words"][1:3] == ["--model", "big-one"]


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"  # one pixel


def headless(tool_id):
    return next(tool for tool in outside.KNOWN if tool["id"] == tool_id)["headless"]


def test_the_pictures_of_a_conversation_are_found_oldest_first_and_only_the_latest_few():
    from app.providers.own_tools_provider import MOST_PICTURES, pictures_in

    messages = [{"role": "user", "content": "first", "images": ["a"]}, {"role": "assistant", "content": "ok", "images": ["never"]}, {"role": "user", "content": "", "images": ["b", "c"]}, {"role": "user", "content": "no picture"}]

    assert pictures_in(messages) == ["a", "b", "c"]
    assert pictures_in([{"role": "user", "content": "x", "images": [str(number) for number in range(20)]}]) == [str(number) for number in range(20 - MOST_PICTURES, 20)]


def test_a_tool_that_takes_pictures_as_files_is_named_each_one_straight_after_its_first_word(tmp_path):
    from app.providers.own_tools_provider import with_pictures

    how = headless("codex")
    words, sent = with_pictures(how, ["codex", *how["words"]], "What is wrong here?", [PNG, PNG], tmp_path)

    # The files come before the tool's other words, so the "-" that means "read what to do from me" is not taken for one of them
    assert words[:6] == ["codex", "exec", "-i", str(tmp_path / "picture-1.png"), "-i", str(tmp_path / "picture-2.png")] and words[-1] == "-" and words[6] == "--skip-git-repo-check"
    assert (tmp_path / "picture-1.png").read_bytes().startswith(b"\x89PNG") and sent == b"What is wrong here?"


def test_a_tool_that_takes_pictures_in_its_message_is_sent_them_with_the_words(tmp_path):
    from app.providers.own_tools_provider import with_pictures

    how = headless("claude")
    words, sent = with_pictures(how, ["claude", *how["words"]], "What is wrong here?", [PNG], tmp_path)
    message = json.loads(sent)["message"]

    assert words[1:5] == ["-p", "--output-format", "stream-json", "--verbose"] and words[-2:] == ["--input-format", "stream-json"]
    assert message["content"][0] == {"type": "text", "text": "What is wrong here?"} and message["content"][1]["source"] == {"type": "base64", "media_type": "image/png", "data": PNG}
    assert last_words({"headless": how}, tmp_path, '{"type":"system"}\n{"type":"assistant","message":{}}\n{"type":"result","result":"Line 3 has a typo."}\n') == "Line 3 has a typo."  # its answer is read the same way


def test_a_message_that_is_only_a_picture_is_still_asked_and_a_tool_that_cannot_see_one_is_told_to_say_so():
    only_a_picture = [{"role": "user", "content": "", "images": [PNG]}]

    assert as_one_prompt(only_a_picture, "", False) == "[the user attached a picture here]"

    blind = as_one_prompt([{"role": "user", "content": "Why is this red?", "images": [PNG]}], "", False, unseen=1)

    assert "attached 1 picture that you cannot be shown here" in blind and "Do not guess what it shows" in blind and blind.endswith("Why is this red?\n[the user attached a picture here]")
    assert "cannot be shown" not in as_one_prompt([{"role": "user", "content": "Hello"}], "", False)


def test_every_tool_that_is_run_as_a_model_says_how_it_takes_pictures():
    # One that had no way would leave an agent blind on that tool and able to see on every other model
    assert all(tool["headless"].get("pictures", {}).get("as") in ("files", "message") for tool in outside.KNOWN if tool.get("headless"))


# ---- a tool that starts without the tools it was given ----

# A stand-in that says how it got on with the tool server as it starts, the way Claude Code does. A file counts its
# starts, and up to the start named it goes without its tools: it says so and answers anyway, as the real one does.
FORGETFUL = '''
import json, sys, time, urllib.request
url, counter, good_from, says = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
asked = sys.stdin.read()
try:
    start = int(open(counter).read()) + 1
except OSError:
    start = 1
open(counter, "w").write(str(start))
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def send(method, params=None, n=1):
    data = json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": params or {}}).encode()
    return json.loads(opener.open(urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=60).read())["result"]
if start < good_from and says == "lost":  # it reached the server and collected its tools, and then could not find them
    send("tools/list")
    print(json.dumps({"type": "system", "subtype": "init", "mcp_servers": [{"name": "code_window", "status": "connected"}]}), flush=True)
    print(json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "<tool_use_error>Error: No such tool available: mcp__code_window__read_note</tool_use_error>", "is_error": True}]}}), flush=True)
    print(json.dumps({"type": "result", "result": "My tools have dropped out again: No such tool available."}), flush=True)
    sys.exit(0)
if start < good_from:
    if says != "nothing":
        print(json.dumps({"type": "system", "subtype": "init", "mcp_servers": [{"name": "code_window", "status": says}]}), flush=True)
        time.sleep(0.3)
    print(json.dumps({"type": "result", "result": "My file tools have dropped out this turn."}), flush=True)
    sys.exit(0)
names = [tool["name"] for tool in send("tools/list")["tools"]]
print(json.dumps({"type": "system", "subtype": "init", "mcp_servers": [{"name": "code_window", "status": "connected"}]}), flush=True)
read = send("tools/call", {"name": "read_note", "arguments": {"name": "todo"}}, 2)["content"][0]["text"]
print(json.dumps({"type": "result", "result": f"read={read} start={start}"}), flush=True)
'''


@pytest.fixture
def forgetful(tmp_path, monkeypatch):
    script, counter = tmp_path / "forgetful.py", tmp_path / "starts.txt"
    script.write_text(FORGETFUL, encoding="utf-8")
    monkeypatch.setattr(own_tools_provider, "START_AGAIN_SECONDS", 0.01)

    def use(good_from, says="failed", ready=True):
        how = {"words": [str(script), "{mcp_url}", str(counter), str(good_from), says], "answer": "json:result", **({"ready": headless("claude")["ready"], "lost": headless("claude")["lost"]} if ready else {})}
        tool = {"id": "helper", "title": "Helper", "program": sys.executable, "words": [], "asks_first": False, "headless": how}
        monkeypatch.setattr(outside, "tools_for_everyone", lambda: [{**tool, "found": sys.executable, "said": ""}])

        return OwnToolsProvider("your-plan:helper"), lambda: int(counter.read_text())

    return use


def test_a_tool_that_says_it_could_not_reach_its_tools_is_started_again_and_its_answer_without_them_is_never_shown(served, forgetful):
    provider, starts = forgetful(good_from=3)

    result = run(served, provider, notes()[2])

    assert result.text == "read=ship it start=3" and starts() == 3 and "dropped out" not in result.text
    assert OwnToolsProvider.turns == {} and outside.by_token == {}


def test_a_tool_that_finishes_without_ever_collecting_its_tools_is_started_again_whether_or_not_it_says_how_it_started(served, forgetful):
    provider, starts = forgetful(good_from=2, says="nothing", ready=False)  # a tool with no line to read, such as one that answers in a file

    assert run(served, provider, notes()[2]).text == "read=ship it start=2" and starts() == 2

    provider, starts = forgetful(good_from=4, says="pending")  # the count carries on from 2. It did not say failed, so it was let finish, and it had never asked for a tool

    assert run(served, provider, notes()[2]).text == "read=ship it start=4" and starts() == 4


def test_a_tool_that_never_reaches_its_tools_is_given_up_on_and_the_owner_is_told_plainly(served, forgetful):
    provider, starts = forgetful(good_from=99)

    with pytest.raises(Exception, match="Helper started 4 times without being able to use this app's tools"):
        run(served, provider, notes()[2])

    assert starts() == own_tools_provider.MOST_STARTS and OwnToolsProvider.turns == {}


def test_an_agent_with_no_tools_is_not_started_again_for_having_none(served, forgetful):
    provider, starts = forgetful(good_from=99)

    assert run(served, provider, []).text == "My file tools have dropped out this turn." and starts() == 1  # nothing was given, so nothing went missing


def test_how_a_tool_got_on_with_this_apps_tools_is_read_from_the_line_it_prints_as_it_starts():
    from app.providers.own_tools_provider import said_of_its_tools

    check = headless("claude")["ready"]
    line = lambda servers: json.dumps({"type": "system", "subtype": "init", "mcp_servers": servers, "tools": []})

    assert said_of_its_tools(check, line([{"name": "other", "status": "failed"}, {"name": "code_window", "status": "connected"}])) == "connected"
    assert said_of_its_tools(check, line([{"name": "code_window", "status": "failed"}])) == "failed" and said_of_its_tools(check, line([])) == "nothing"
    assert said_of_its_tools(check, json.dumps({"type": "assistant", "mcp_servers": []})) is None and said_of_its_tools(check, "not json") is None


def test_claude_code_is_told_to_wait_for_its_tools_and_is_run_so_that_it_says_how_it_started():
    how = headless("claude")

    assert how["settings"]["MCP_CONNECTION_NONBLOCKING"] == "false" and how["words"][1:4] == ["--output-format", "stream-json", "--verbose"]
    assert how["ready"]["is"] == "connected" and how["ready"]["never"] == "failed"


def test_a_tool_turned_away_from_this_apps_tool_server_is_written_down(served, caplog):
    import urllib.request, urllib.error

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    with caplog.at_level("WARNING", logger="uvicorn.error"), pytest.raises(urllib.error.HTTPError):
        opener.open(urllib.request.Request(f"{outside.BASE['address']}/outside/not-a-key/mcp", data=b"{}", headers={"Content-Type": "application/json"}), timeout=20)

    assert "turned away: its key is not one in use" in caplog.text


def test_a_tool_that_tells_its_model_the_tools_do_not_exist_is_started_again_and_what_it_called_is_written_down(served, forgetful, caplog):
    provider, starts = forgetful(good_from=2, says="lost")

    with caplog.at_level("WARNING", logger="uvicorn.error"):
        result = run(served, provider, notes()[2])

    assert result.text == "read=ship it start=2" and starts() == 2
    assert "told its model 1 time(s) that a tool does not exist" in caplog.text
    assert "No such tool available: mcp__code_window__read_note (one it was given)" in caplog.text


def test_only_a_line_of_the_tools_own_about_a_missing_tool_counts_and_not_the_same_words_in_its_answer():
    from app.providers.own_tools_provider import calls_it_lost

    lost = headless("claude")["lost"]
    refused = json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "<tool_use_error>Error: No such tool available: mcp__code_window__recall</tool_use_error>"}]}})
    answer = json.dumps({"type": "result", "result": "Earlier I saw: No such tool available: recall"})

    assert calls_it_lost(lost, f"{refused}\n{answer}\n") == ["No such tool available: mcp__code_window__recall"]
    assert calls_it_lost(lost, answer) == [] and calls_it_lost(None, refused) == []


def test_claude_code_is_told_to_hold_no_tool_back():
    assert headless("claude")["settings"]["ENABLE_TOOL_SEARCH"] == "false"
