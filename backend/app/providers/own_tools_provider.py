"""The owner's own coding tools, such as Claude Code and Codex, used as the model behind an agent.

An agent set to one of these works exactly like any other: the same chat box, the same tools, the same approvals,
locks, review and workflows. The only difference is who does the thinking. In place of a paid request to a provider,
the tool the owner is already signed in to is run without its own screen, on their plan with it, and is handed this
app's tool server holding the very tools the agent was given. Its own built-in tools are switched off, so everything it
does goes through this app the way any agent's work does.

How that fits the run loop, which asks a model for one step at a time: the tool is started once for a turn and kept
running. Each time it calls one of the tools, the call is handed back to the loop as that step, and the tool is left
waiting. The loop runs the call, with every check it makes for any model, and asks for the next step. That gives the
waiting tool its answer and it carries on, until it has no more calls and its last words are the reply.

Nothing here knows one tool from another: how each is run without its screen is a few lines beside how it is run in a
terminal."""
import asyncio
import json
import logging
import secrets
import shutil
import base64
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from app.runtime.types import ModelInfo, ModelReply, ToolCall

LOG = logging.getLogger("uvicorn.error")

NAME = "own-tools"


def tools_of():
    """Where the owner's tools are described. Fetched when first needed: it is built on things that are built on the
    list of providers, which this is part of."""
    from app.runtime import outside

    return outside


def terminals_of():
    from app.runtime import terminals

    return terminals

PREFIX = "your-plan:"  # how these models are named, so one is never taken for a provider's own
IDLE_SECONDS = 3600  # a turn nobody came back to is ended after this long
MOST_STARTS = 4  # a tool that starts without this app's tools is started again, this many times at most
START_AGAIN_SECONDS = 1.0  # the wait before the second start, and one more of these before each start after it
LOG = logging.getLogger("uvicorn.error")
GATHER_SECONDS = 0.15  # a tool that makes several calls at once makes them within this


def model_of(tool, name=""):
    """How a tool is named as a model: by itself for whichever model the tool picks, or with one of its maker's models
    after it, as in your-plan:claude/opus."""
    return f"{PREFIX}{tool['id']}{'/' + name if name else ''}"


def parts_of(model_id):
    """The tool a model id names, and which of its maker's models, if it names one."""
    tool, _, name = (model_id or "").removeprefix(PREFIX).partition("/")

    return tool, name


class Turn:
    """One run of a tool for one message, kept going across the steps the loop asks for."""

    def __init__(self, loop):
        self.loop = loop
        self.token = secrets.token_urlsafe(32)
        self.folder = tempfile.mkdtemp(prefix="code-window-turn-")
        self.events = asyncio.Queue()  # ("call", id, name, arguments), ("done", text) or ("failed", why)
        self.waiting = {}  # call id -> the future its answer is put in
        self.tools = []
        self.process = None
        self.touched = time.monotonic()
        self.ended = False
        self.listed = False  # whether the tool has collected its tools from this app, in the start now running
        self.called = False  # whether it has called one of them, in any start

    # ---- this app's tool server, as the tool reaches it ----

    async def answer(self, message):
        method, number = message.get("method"), message.get("id")

        def reply(result=None, error=None):
            return {"jsonrpc": "2.0", "id": number, **({"error": error} if error else {"result": result})}

        if number is None:
            return None

        if method == "initialize":
            wanted = (message.get("params") or {}).get("protocolVersion") or "2025-06-18"

            return reply({"protocolVersion": wanted, "capabilities": {"tools": {}}, "serverInfo": {"name": tools_of().SERVER_NAME, "version": "1"}})

        if method == "ping":
            return reply({})

        if method == "tools/list":
            self.listed = True

            return reply({"tools": [{"name": tool.name, "description": tool.description, "inputSchema": tool.parameters} for tool in self.tools]})

        if method == "tools/call":
            params = message.get("params") or {}
            call_id, done = f"call_{uuid.uuid4().hex[:24]}", self.loop.create_future()
            self.called = True
            self.waiting[call_id] = done
            self.events.put_nowait(("call", call_id, str(params.get("name") or ""), params.get("arguments") if isinstance(params.get("arguments"), dict) else {}))
            text = await done

            return reply({"content": [{"type": "text", "text": str(text)}], "isError": str(text).startswith("Error:")})

        return reply(error={"code": -32601, "message": "Not something this server does."})

    def end(self):
        if self.ended:
            return

        self.ended = True
        tools_of().by_token.pop(self.token, None)

        for done in self.waiting.values():
            if not done.done():
                done.set_result("Error: the job was stopped.")

        try:
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
        except OSError:
            pass

        shutil.rmtree(self.folder, ignore_errors=True)


MOST_PICTURES = 8  # the most recent pictures of a conversation that a tool is given


def pictures_in(messages):
    """The pictures the user attached in this conversation, oldest first, as the page sent them: PNG, in base64."""
    found = [image for message in messages if message.get("role") == "user" for image in message.get("images") or [] if isinstance(image, str) and image]

    return found[-MOST_PICTURES:]


def as_one_prompt(messages, system, in_prompt, unseen=0):
    """The conversation so far as the one piece of text the tool is given. The latest message is what it is asked to
    do, and what came before is there for it to read. unseen is how many pictures the user attached that this tool
    has no way of being given: it is told so, so that it says it cannot see them and does not guess what they show."""
    said = []

    for message in messages:
        text = message.get("content")

        if isinstance(text, list):  # a message in parts: its words are kept here, and its pictures are given separately
            text = "\n".join(str(part.get("text") or "") for part in text if isinstance(part, dict))

        if message.get("role") in ("user", "assistant") and isinstance(text, str) and (text.strip() or message.get("images")):
            said.append((message["role"], text.strip() + ("\n[the user attached a picture here]" if message.get("images") else "")))

    if not said:
        return ""

    earlier = "\n\n".join(f"{'The user' if role == 'user' else 'You'} said:\n{text}" for role, text in said[:-1])
    blind = f"<note>\nThe user attached {unseen} picture{'' if unseen == 1 else 's'} that you cannot be shown here. Say plainly that you cannot see {'it' if unseen == 1 else 'them'} and ask for the text or a description. Do not guess what {'it shows' if unseen == 1 else 'they show'}.\n</note>" if unseen else ""
    parts = [f"<instructions>\n{system}\n</instructions>" if in_prompt and system else "", f"<earlier_in_this_conversation>\n{earlier}\n</earlier_in_this_conversation>" if earlier else "", blind, said[-1][1].strip()]

    return "\n\n".join(part for part in parts if part)


def with_pictures(how, words, prompt, pictures, folder):
    """The words a tool is started with and what it is sent, changed so that it is given the pictures too, in the way
    its own row says it takes them. Returns the words and what to send."""
    way = how["pictures"]

    if way["as"] == "files":  # each saved as a file and named on the command line
        named = []

        for number, picture in enumerate(pictures, 1):
            file = Path(folder) / f"picture-{number}.png"
            file.write_bytes(base64.b64decode(picture))
            named += [word.replace("{picture}", str(file)) for word in way["words"]]

        at = 1 + way.get("after", len(words) - 1)  # counted in the tool's own words, which come after the program

        return [*words[:at], *named, *words[at:]], prompt.encode("utf-8")

    # In the message itself: one line of JSON holding the words and each picture
    content = [{"type": "text", "text": prompt}, *({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": picture}} for picture in pictures)]
    swapped = [way.get("swap", {}).get(word, word) for word in words]

    return [*swapped, *way["words"]], (json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n").encode("utf-8")


def said_of_its_tools(check, line):
    """How the tool says it got on with this app's tool server, in its own word for it, when this line it printed is the
    one that says. None for any other line. check is the tool's own row for reading that line."""
    try:
        found = json.loads(line)
    except ValueError:
        return None

    if not isinstance(found, dict) or any(found.get(name) != value for name, value in check["line"].items()):
        return None

    servers = found.get(check["servers"])

    for server in servers if isinstance(servers, list) else []:
        if isinstance(server, dict) and server.get("name") == tools_of().SERVER_NAME:
            return str(server.get(check["state"]) or "nothing")

    return "nothing"


def calls_it_lost(lost, printed):
    """What the tool printed each time it told its own model that a tool it called does not exist, by its row for
    reading that. Those calls never reached this app."""
    found = []

    for line in printed.splitlines() if lost else []:
        if lost["says"] not in line:
            continue

        try:
            read = json.loads(line)
        except ValueError:
            continue

        if isinstance(read, dict) and all(read.get(name) == value for name, value in lost["line"].items()):
            at = line.index(lost["says"])
            found.append(line[at:at + len(lost["says"]) + 90].split("<")[0].split('"')[0].split("\\")[0].strip())

    return found


def run_once(turn, words, environment, sent, check):
    """Starts the tool and waits for it. Returns what it printed, what it complained of, its exit code, and what it
    said of this app's tool server as it started (None when it does not say). A tool that says it could not reach the
    server is stopped there, before it answers as though it had no tools."""
    with open(Path(turn.folder) / "complaints.txt", "wb") as complaints:  # kept in a file: a pipe nobody reads fills up and stops the tool
        process = turn.process = subprocess.Popen(words, cwd=turn.folder, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=complaints)

        def give():
            try:
                process.stdin.write(sent)
                process.stdin.close()
            except OSError:  # it stopped before it had read everything
                pass

        threading.Thread(target=give, daemon=True, name=f"own-tool-in-{turn.token[:8]}").start()
        printed, state = [], None

        for raw in process.stdout:
            line = raw.decode("utf-8", "replace")
            printed.append(line)

            if check and state is None:
                state = said_of_its_tools(check, line)

                if state == check["never"]:
                    process.kill()
                    break

        process.stdout.close()
        process.wait()

    said = (Path(turn.folder) / "complaints.txt").read_text(encoding="utf-8", errors="replace")

    return "".join(printed), said, process.returncode, state


def without_tools(turn, check, state, code):
    """Whether a start of the tool went without the tools it was given: it said it could not reach them, or it finished
    without ever collecting them. A start that ended badly is left to be reported as that."""
    if not turn.tools or turn.called:
        return False

    if check and state == check["never"]:
        return True

    return code == 0 and not turn.listed and not (check and state == check["is"])


def last_words(tool, folder, printed):
    """What the tool said at the end, read the way that tool gives it."""
    how = tool["headless"]["answer"]

    if how == "file":
        try:
            return (Path(folder) / "answer.txt").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""

    for line in reversed(printed.strip().splitlines()):  # one piece of JSON, with its words under the name given after "json:"
        try:
            found = json.loads(line)
        except ValueError:
            continue

        if isinstance(found, dict) and isinstance(found.get(how.split(":", 1)[1]), str):
            return found[how.split(":", 1)[1]].strip()

    return ""


class OwnToolsProvider:
    """The same few calls every provider answers to, answered by a tool the owner has on this computer."""

    turns = {}  # token -> Turn, for every turn under way in this server
    context = None

    def __init__(self, model_id=None):
        self.model = model_id

    async def list_models(self):
        """One model for each tool that is on this computer and can be run without its screen."""
        usable = [tool for tool in await asyncio.to_thread(tools_of().tools_for_everyone) if tool["found"] and tool.get("headless")]

        # Each tool once for whichever model it picks itself, then once for each model the owner listed for it
        return [ModelInfo(id=model_of(tool, name), provider=NAME, kind="chat") for tool in usable for name in ["", *(tool.get("models") or [] if tool["headless"].get("model_words") else [])]]

    def tool(self):
        found = next((tool for tool in tools_of().tools_for_everyone() if tool["id"] == parts_of(self.model)[0]), None)

        if found is None or not found["found"] or not found.get("headless"):
            raise RuntimeError(f"{parts_of(self.model)[0] or 'That tool'} was not found on this computer. Open Set up tools in the Code window's terminal to install it, or to say where it is.")

        return found

    def turn_for(self, messages):
        """The turn these messages belong to: the one that made a call whose answer is now among them."""
        answered = {message.get("tool_call_id") for message in messages if message.get("role") == "tool"}

        for turn in list(self.turns.values()):
            if time.monotonic() - turn.touched > IDLE_SECONDS:
                self.turns.pop(turn.token, None)
                turn.end()
            elif answered & set(turn.waiting):
                return turn

        return None

    def begin(self, messages, tools, system):
        tool = self.tool()
        turn = Turn(asyncio.get_running_loop())
        turn.tools = list(tools)
        how = tool["headless"]
        folder = Path(turn.folder)
        made = {"mcp_url": f"{tools_of().own_base()}/outside/{turn.token}/mcp", "answer_file": str(folder / "answer.txt"), "system_file": str(folder / "system.txt"), "mcp_file": str(folder / "mcp.json")}

        (folder / "system.txt").write_text(system or "", encoding="utf-8")
        (folder / "mcp.json").write_text(json.dumps({"mcpServers": {tools_of().SERVER_NAME: {"type": "http", "url": made["mcp_url"]}}}), encoding="utf-8")

        wanted = parts_of(self.model)[1]
        choice = [word.replace("{model}", wanted) for word in how.get("model_words") or []] if wanted else []
        words = [tool["found"], *choice, *[tools_of().filled(word, made) for word in how["words"]]]
        environment = {**terminals_of().held_back(terminals_of().clean_environment(), tool.get("own_keys") or tools_of().PAID_KEYS), **(how.get("settings") or {})}
        pictures = pictures_in(messages)
        prompt = as_one_prompt(messages, system, how.get("system_in_prompt"), unseen=0 if how.get("pictures") else len(pictures))
        sent = prompt.encode("utf-8")

        if pictures and how.get("pictures"):
            try:
                words, sent = with_pictures(how, words, prompt, pictures, turn.folder)
            except (ValueError, OSError):  # a picture that could not be read is treated as one the tool cannot be shown
                sent = as_one_prompt(messages, system, how.get("system_in_prompt"), unseen=len(pictures)).encode("utf-8")

        tools_of().by_token[turn.token] = turn
        self.turns[turn.token] = turn

        def run():
            try:
                check = how.get("ready")

                for start in range(1, MOST_STARTS + 1):
                    turn.listed = False
                    printed, complaints, code, state = run_once(turn, words, environment, sent, check if turn.tools else None)
                    lost = calls_it_lost(how.get("lost"), printed) if turn.tools else []
                    bare = without_tools(turn, check, state, code) or bool(lost and not turn.called)

                    if turn.ended:
                        return

                    if check and turn.tools and state != check["is"]:  # written down each time, to show afterwards what happened
                        LOG.warning("%s said this of the app's tools as it started: %s (start %d of %d)", tool["title"], state or "nothing at all", start, MOST_STARTS)

                    if lost:  # the names are written down: one that was given and still not found was held back by the tool itself
                        given = {tool.name for tool in turn.tools}
                        LOG.warning("%s told its model %d time(s) that a tool does not exist (start %d of %d): %s", tool["title"], len(lost), start, MOST_STARTS, "; ".join(f"{said} ({'one it was given' if any(said.endswith(name) for name in given) else 'not one it was given'})" for said in lost[:6]))

                    if not bare:
                        break

                    # It went without the tools it was given, so whatever it said was said without them. It has done
                    # nothing, since doing anything takes a tool, so starting it again repeats nothing
                    LOG.warning("%s started without this app's tools.%s", tool["title"], " Starting it again." if start < MOST_STARTS else "")

                    if start < MOST_STARTS:
                        time.sleep(START_AGAIN_SECONDS * start)

                text = "" if bare else last_words(tool, turn.folder, printed)

                if bare:
                    event = ("failed", f"{tool['title']} started {MOST_STARTS} times without being able to use this app's tools, so what it said without them is not shown. Nothing was changed. Send your message again. If it keeps happening, restart the app with start.bat restart.")
                elif code != 0 and not text:
                    why = (complaints.strip() or printed.strip())[-600:]
                    event = ("failed", f"{tool['title']} stopped without an answer. It said: {why or 'nothing'}")
                elif code != 0:  # it gave up and said why, which is nearly always that it is not signed in
                    event = ("done", f"{text}\n\n{tool['title']} stopped with that. If it is asking you to sign in: in the Code window's terminal bar open Run a tool, choose Set up tools, and press Sign in beside {tool['title']}.")
                else:
                    event = ("done", text or f"{tool['title']} finished without saying anything.")
            except OSError as error:
                event = ("failed", f"{tool['title']} could not be started: {error}")

            turn.loop.call_soon_threadsafe(turn.events.put_nowait, event)

        threading.Thread(target=run, daemon=True, name=f"own-tool-{turn.token[:8]}").start()

        return turn

    def finish(self, turn):
        self.turns.pop(turn.token, None)
        turn.end()

    async def complete(self, messages, tools, system=None):
        turn = self.turn_for(messages)

        if turn is None:
            turn = self.begin(messages, tools, system)
        else:  # the loop has run the calls handed to it: each answer goes back to the tool, which has been waiting for it
            for message in messages:
                done = turn.waiting.get(message.get("tool_call_id")) if message.get("role") == "tool" else None

                if done is not None and not done.done():
                    done.set_result(message.get("content") if isinstance(message.get("content"), str) else json.dumps(message.get("content")))

            for call_id in [call_id for call_id, done in turn.waiting.items() if done.done()]:
                turn.waiting.pop(call_id)

        turn.touched = time.monotonic()

        try:
            event = await turn.events.get()
        except asyncio.CancelledError:  # the user stopped the job, or the loop gave up waiting
            self.finish(turn)
            raise

        if event[0] == "failed":
            self.finish(turn)
            raise RuntimeError(event[1])

        if event[0] == "done":
            self.finish(turn)

            return ModelReply(message=event[1])

        calls = [event]
        await asyncio.sleep(GATHER_SECONDS)  # calls it made together are handed over together

        while not turn.events.empty() and turn.events._queue[0][0] == "call":
            calls.append(turn.events.get_nowait())

        turn.touched = time.monotonic()

        return ModelReply(tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments) for _, call_id, name, arguments in calls])
