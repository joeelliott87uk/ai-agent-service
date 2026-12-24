import asyncio
import inspect
import json
import logging
import os
import time
from dataclasses import dataclass, field

from dotenv import load_dotenv
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from app.runtime import abilities, failures, vault
from app.runtime.capabilities import VISION
from app.runtime.permissions import Permissions
from app.runtime.types import ToolResult, forget_thinking

PHASE_MARK = "[Workflow phase "  # the same mark app/runtime/workflows.py puts at the start of a phase's instructions

load_dotenv()

LOG = logging.getLogger("uvicorn.error")


def env_int(name, default):
    raw = os.getenv(name)
    if not raw:
        return default

    try:
        value = int(raw)
    except ValueError:
        return default

    return value if value > 0 else default


MODEL_TIMEOUT_SECONDS = env_int("MODEL_TIMEOUT_SECONDS", 300)
TOOL_TIMEOUT_SECONDS = env_int("TOOL_TIMEOUT_SECONDS", 60)
CLEANUP_SECONDS = 5
SPEND_CHECK = "keep_spending"  # what the owner is asked to approve when a job's spend reaches the amount they set
PARALLEL_TOOL_CALLS = env_int("PARALLEL_TOOL_CALLS", 8)  # the most calls of one turn that run at the same time. 1 runs them one by one
MAX_SAME_RESULT = 2
# A conversation is only ever added to. Nothing already sent to the model is changed, because that would throw away the
# provider's cache of everything after it and, on models that sign their reasoning, the reasoning as well. The one exception
# is a roll-over: when the conversation has grown to this many characters (about four to a token), old tool output is
# shortened in a single sweep, and then it is left alone again until it has grown back.
ROLL_OVER_CHARS = env_int("ROLL_OVER_CHARS", 400_000)
ROLL_OVER_GAP = 4  # after a roll-over the conversation must grow by this fraction of the limit before there is another
IMAGE_CHARS = 6_000  # what a picture counts as when the conversation is measured
MAX_RESULT_CHARS = 40_000  # one tool result is never longer than this. It is cut once, as it arrives, and never again
KEEP_RECENT = 8  # at a roll-over, up to this many of the newest tool results are kept whole
KEEP_NEWEST = 2  # and at least this many, however big they are
GONE = "[This older output was removed to save space. Use recall_output with step {step} if you need it.]"
SHRINK_ABOVE = 1_500  # older output longer than this is shortened
KEEP_HEAD = 400  # how much of the start of it is kept
CHARS_PER_TOKEN = 4
REPLY_SHARE = 0.2  # this much of what a model takes at once is left free for its reply
TOO_BIG_TEXT = (
    "Stopped: this model takes about {tokens:,} tokens at once, and the agent's instructions, its tools and your message "
    "need about {needed:,}. Nothing was sent. Choose a model with more room for this agent."
)
SCREENSHOT_TEXT = "The pictures you asked to look at are attached, in the order you asked for them."

REPEAT_TEXT = (
    "Error: you have already made this exact call twice and got the same result both times. "
    "Do not repeat it: use what you already have, try something different, or tell the user you are stuck."
)
CHECKIN_TEXT = (
    "Check-in: in your next turn, along with your next tool call, write one or two plain sentences telling the user "
    "where you are against the goal and what you will do next. Do not stop to write it on its own."
)

STOPPED_TEXT = "Stopped: the run was stopped."
INTERRUPTED_TEXT = "Stopped: you stopped the run before this finished."


@dataclass
class AgentResult:
    text: str | None
    image: str | None = None
    steps: list = field(default_factory=list)
    stopped_early: bool = False
    stop_reason: str | None = None
    trace: list = field(default_factory=list)
    reason: str | None = None  # why a paused run paused, in a sentence for the user
    kind: str | None = None  # what sort of failure it was, so the right ones can be tried again later


class Stopped(Exception):
    """The user asked the run to stop while it was waiting on something."""


def with_left_out(shape, arguments):
    """The arguments with nothing in each place a model left out that may be nothing. One model sends null for what it
    has no value for and another leaves it out: both mean the same, and both are taken."""
    if not isinstance(arguments, dict) or not isinstance(shape, dict):
        return arguments

    made = dict(arguments)

    for name, inner in (shape.get("properties") or {}).items():
        kinds = inner.get("type") if isinstance(inner, dict) else None

        if name not in made and isinstance(kinds, list) and "null" in kinds:
            made[name] = None
        elif isinstance(made.get(name), dict):
            made[name] = with_left_out(inner, made[name])

    return made


def as_called(function, arguments):
    """The arguments a tool's function is called with: one given as nothing is left out where the function has its own
    value for when it is not given, so null and left out reach it the same way."""
    try:
        takes = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return arguments

    return {name: value for name, value in arguments.items() if value is not None or name not in takes or takes[name].default is inspect.Parameter.empty}


def check_arguments(tool, arguments):
    if not isinstance(arguments, dict):
        return f"arguments must be a JSON object, got {type(arguments).__name__}"

    error = best_match(Draft202012Validator(tool.parameters).iter_errors(with_left_out(tool.parameters, arguments)))
    if error is None:
        return None

    where = ".".join(str(part) for part in error.path)
    return f"{where}: {error.message}" if where else error.message


async def execute(tool, arguments):
    arguments = as_called(tool.function, arguments)

    if inspect.iscoroutinefunction(tool.function):
        return await tool.function(**arguments)

    result = await asyncio.to_thread(tool.function, **arguments)

    # A plain function that hands back unfinished async work, such as a lambda wrapped round an async function, is finished here.
    # Without this the tool would seem to succeed at once, having done nothing
    return await result if inspect.isawaitable(result) else result


async def interruptible(awaitable, stop):
    """Waits for the awaitable, but gives up the moment the user asks to stop.

    Giving up cancels it, so a model request is dropped and a command is killed
    rather than being left to finish, and be paid for, with nobody listening.
    """
    if stop is None:
        return await awaitable

    work = asyncio.ensure_future(awaitable)
    halt = asyncio.ensure_future(stop.wait())

    try:
        await asyncio.wait({work, halt}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        work.cancel()
        halt.cancel()
        raise

    halt.cancel()

    if work.done():
        return work.result()

    work.cancel()
    await asyncio.wait({work}, timeout=CLEANUP_SECONDS)

    raise Stopped


def size_of(messages):
    """Roughly how much of the model's context a conversation takes, in characters."""
    total = 0

    for message in messages:
        total += len(message.get("content") or "") + IMAGE_CHARS * len(message.get("images") or [])

        for call in message.get("tool_calls") or []:
            total += len(json.dumps(call.arguments, default=str))

    return total


def fitted(result):
    """A tool result short enough to keep for the whole run. An over-long one is cut here, once, before the model ever sees
    it, so it never has to be changed afterwards."""
    if len(result) <= MAX_RESULT_CHARS:
        return result

    half = MAX_RESULT_CHARS // 2

    return f"{result[:half]}\n[... {len(result) - MAX_RESULT_CHARS} characters in the middle were left out because the output was too long. Ask for it in smaller parts if you need them ...]\n{result[-half:]}"


def room_in(provider, system, tools):
    """How many characters of conversation the model has room for, when its provider says how much it takes at once.
    None when the provider does not say. What the instructions and the tools take is counted first, and a part is left
    free for the reply."""
    tokens = getattr(provider, "context", None)

    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens <= 0:
        return None

    fixed = len(system or "") + sum(len(tool.name) + len(tool.description) + len(json.dumps(tool.parameters)) for tool in tools)

    return int(tokens * CHARS_PER_TOKEN * (1 - REPLY_SHARE)) - fixed


def fit(messages, room):
    """Brings a conversation down to the room a model has. Old tool output is shortened first, then the oldest messages
    are left out, whole turns at a time, and never the newest one. Returns True when it fits."""
    if size_of(messages) <= room:
        return True

    compact(messages, room // 2)

    while size_of(messages) > room and len(messages) > 1:
        del messages[0]

        while len(messages) > 1 and messages[0]["role"] != "user":  # a reply or a result is never left without what it answers
            del messages[0]

        forget_thinking(messages, 0)

    return size_of(messages) <= room


def roll_over_due(messages, limit=None):
    return ROLL_OVER_CHARS > 0 and size_of(messages) >= (ROLL_OVER_CHARS if limit is None else limit)


def next_roll_over(messages):
    """How big the conversation must get before it is rolled over again: the limit, or a good way past where it stands now
    if shortening could not bring it under, so a conversation that cannot shrink is not changed at every step."""
    return max(ROLL_OVER_CHARS, size_of(messages) + ROLL_OVER_CHARS // ROLL_OVER_GAP)


def whole_results(messages, steps, room):
    """How many of the newest tool results stay whole at a roll-over: as many as fit in the room allowed, and always the last two."""
    kept, used = 0, 0

    for step in reversed(steps):
        used += len(messages[step]["content"])

        if kept >= KEEP_NEWEST and used > room:
            break

        kept += 1

    return kept


def compact(messages, room=None):
    """A roll-over: shortens old tool output and drops old screenshots, so a run that lasts hours does not carry everything it
    ever read. It happens only when the conversation is nearly too big, never on a timer, because every time it does the
    provider's cache is lost from the first message that changed and the reasoning of every later reply cannot be sent
    back. That reasoning is marked here so it is left out. Returns True when something was changed."""
    steps = [i for i, m in enumerate(messages) if m["role"] == "tool"]
    keep = KEEP_RECENT if room is None else min(KEEP_RECENT, whole_results(messages, steps, room))
    changed = []

    for step in steps[:-keep]:
        message = messages[step]
        text = message["content"]

        if PHASE_MARK in text:
            continue  # a workflow phase's instructions are the plan the run is following: they stay whole however long it runs

        if len(text) > SHRINK_ABOVE:
            message["content"] = (
                f"{text[:KEEP_HEAD]}\n[... {len(text) - KEEP_HEAD} more characters of this older output were removed to save space. "
                f"If you need them, use recall_output with step {step}, or run the command or read the file again.]"
            )
            changed.append(step)

    if room is not None:
        # On a very long run even the shortened results add up. The oldest of them are then reduced to a line each, oldest
        # first, until the conversation is back down to the room it was given
        total = size_of(messages)

        for step in steps[:-keep]:
            if total <= room:
                break

            text = messages[step]["content"]

            if PHASE_MARK in text or len(text) <= len(GONE) + 20:
                continue

            messages[step]["content"] = GONE.format(step=step)
            total -= len(text) - len(messages[step]["content"])
            changed.append(step)

    shots = [(i, m) for i, m in enumerate(messages) if m["role"] == "user" and m.get("images") and m["content"] == SCREENSHOT_TEXT]

    for index, message in shots[:-1]:
        message["images"] = []
        message["content"] = "An earlier screenshot was removed to save space."
        changed.append(index)

    if changed:
        forget_thinking(messages, min(changed))

    return bool(changed)


def approval_needed(tool, call):
    needs = tool.needs_approval

    return bool(needs(call.arguments)) if callable(needs) else bool(needs)


def call_key(call):
    return call.name, json.dumps(call.arguments, sort_keys=True, default=str)


def stuck(seen, call):
    """True when this exact call has already come back the same way more than once, so repeating it is going nowhere."""
    entry = seen.get(call_key(call))

    return entry is not None and entry[1] >= MAX_SAME_RESULT


def remember(seen, call, result):
    if result == REPEAT_TEXT:
        return

    key = call_key(call)
    last, count = seen.get(key, (None, 0))
    seen[key] = (result, count + 1 if result == last else 1)


def saved(checkpoint, messages):
    """Writing a checkpoint must never be able to break a run, but a failure to write one is worth a line in the log."""
    if checkpoint is None:
        return

    try:
        checkpoint(messages)
    except Exception:
        LOG.exception("Could not save a checkpoint")


async def hook(before_tool, call, messages):
    """Lets something act just before a tool runs, such as saving a snapshot. It must never be able to break a run."""
    if before_tool is None:
        return

    try:
        await before_tool(call, messages)
    except Exception:
        LOG.exception("A step before a tool call failed")


TOLD_MARK = "[The user says this while you are working. Take it into account from here on, and carry on unless it tells you to stop.]"


def take(interject):
    """What the user has said to a run since it last looked. Asking must never be able to break the run."""
    if interject is None:
        return []

    try:
        return [text for text in interject() if text]
    except Exception:
        return []


def notify(progress, event):
    """Progress reporting must never be able to break a run."""
    if progress is None:
        return

    try:
        progress(event)
    except Exception:
        pass


async def refusal(approve, call, stop):
    """None when the user approved the call, otherwise the reason it must not run."""
    if approve is None:
        return f"Error: {call.name} needs the user's approval, which is not available here."

    try:
        approved = await interruptible(approve(call.name, call.arguments), stop)
    except Stopped:
        approved = False
    except Exception as error:
        return f"Error: could not ask the user to approve {call.name}: {error}"

    if approved:
        return None

    why = getattr(approved, "reason", "")  # a no can come with the user's reason for it

    return f"Error: the user did not approve this {call.name} call, so it was not run.{f' Their reason: {why}' if why else ''}"


def batches(calls, tool_map):
    """The calls of one turn in the groups they run in. Calls next to each other that are safe side by side make one
    group and run at the same time. Every other call is a group of its own, so anything that changes something still
    happens in the order the model asked for it."""
    groups = []
    together = False

    for call in calls:
        tool = tool_map.get(call.name)
        side_by_side = tool is not None and tool.parallel

        if side_by_side and together:
            groups[-1].append(call)
        else:
            groups.append([call])

        together = side_by_side

    return groups


def sees(provider):
    return abilities.has(provider, VISION)


async def told_in_words(pictures, stop):
    """A model that cannot see is told what the pictures show by one that can, so a tool that looks works on any model."""
    try:
        return await interruptible(asyncio.wait_for(abilities.in_words(pictures), MODEL_TIMEOUT_SECONDS), stop)
    except Stopped:
        return INTERRUPTED_TEXT
    except Exception as error:
        return f"The pictures could not be described for you: {error}"


async def run_loop(
    provider,
    messages,
    tools,
    max_steps=25,
    system=None,
    model_timeout=MODEL_TIMEOUT_SECONDS,
    tool_timeout=TOOL_TIMEOUT_SECONDS,
    permissions=None,
    approve=None,
    deadline_seconds=None,
    progress=None,
    stop=None,
    checkin_every=None,
    checkpoint=None,
    before_tool=None,
    budget=None,
    interject=None,
    hold=None,
):
    permissions = permissions or Permissions()
    # The tools and the system prompt are normally fixed for a run. Either can be given as a function instead, for a run
    # whose rules can change part way through, such as one that adopts a workflow the user has just approved
    listed = tools() if callable(tools) else tools
    tool_map = {tool.name: tool for tool in listed}
    offered = permissions.filter(listed)
    steps = []
    trace = []
    image = None

    deadline = time.monotonic() + deadline_seconds if deadline_seconds else None
    seen = {}
    roll_at = ROLL_OVER_CHARS
    quiet = 0

    def stopped():
        return stop is not None and stop.is_set()

    def halted():
        return AgentResult(
            text=STOPPED_TEXT, image=image, steps=steps, stopped_early=True, stop_reason="stopped", trace=trace,
        )

    gate = asyncio.Semaphore(PARALLEL_TOOL_CALLS)
    saving = asyncio.Lock()

    saved(checkpoint, messages)

    for _ in range(max_steps):
        if stopped():
            return halted()

        if deadline and time.monotonic() > deadline:
            return AgentResult(
                text=f"Stopped: the run reached its time limit of {deadline_seconds / 60:g} minutes.", image=image, steps=steps,
                stopped_early=True, stop_reason="time_limit", trace=trace,
            )

        for told in take(interject):  # what the user has said since the last step, heard before the model is asked again
            messages.append({"role": "user", "content": f"{TOLD_MARK}\n{told}"})
            notify(progress, {"kind": "told", "text": told})

        if budget is not None and budget.exceeded():
            return AgentResult(text=budget.stop_text(), image=image, steps=steps, stopped_early=True, stop_reason="budget", trace=trace)

        if budget is not None and budget.check_due() and approve is not None:
            # The owner asked to be consulted as a job's spend grows. Nothing more is bought until they answer
            try:
                carry_on = await interruptible(approve(SPEND_CHECK, {"spent_so_far": f"${budget.total:.2f}", "asked_every": f"${budget.ask_every:.2f}"}), stop)
            except Stopped:
                return halted()
            except Exception:
                carry_on = False

            if not carry_on:
                return AgentResult(
                    text=f"Stopped: the job had spent ${budget.spent:.2f} and was not given the go-ahead to spend more. Its work is saved, so it can be resumed.",
                    image=image, steps=steps, stopped_early=True, stop_reason="spend_check", trace=trace,
                )

            budget.check_passed()

        if callable(tools) and tools() is not listed:
            listed = tools()
            tool_map = {tool.name: tool for tool in listed}
            offered = permissions.filter(listed)

        said = system() if callable(system) else system
        room = room_in(provider, said, offered)

        if room is not None and size_of(messages) > room:
            fits = fit(messages, room)
            trace.append({"kind": "roll_over", "seconds": 0, "ok": fits, "chars": size_of(messages)})
            saved(checkpoint, messages)

            if not fits:
                return AgentResult(
                    text=TOO_BIG_TEXT.format(tokens=provider.context, needed=(size_of(messages) - room) // CHARS_PER_TOKEN + provider.context),
                    image=image, steps=steps, stopped_early=True, stop_reason="too_big", trace=trace,
                )

        notify(progress, {"kind": "model"})
        started = time.perf_counter()
        attempt = 0
        while True:
            try:
                reply = await interruptible(asyncio.wait_for(provider.complete(messages, offered, said), model_timeout), stop)
                break
            except Stopped:
                trace.append({"kind": "model", "seconds": time.perf_counter() - started, "ok": False})
                return halted()
            except asyncio.TimeoutError:
                trace.append({"kind": "model", "seconds": time.perf_counter() - started, "ok": False})
                return AgentResult(
                    text=f"Stopped: the model did not respond within {model_timeout:g} seconds.",
                    image=image,
                    steps=steps,
                    stopped_early=True,
                    stop_reason="model_timeout",
                    trace=trace,
                )
            except Exception as error:
                failure = failures.classify_failure(error)
                LOG.warning("The model request failed (%s): %s", failure.kind, error)

                if failure.kind == "unknown":
                    raise

                delays = failures.RETRY_DELAYS

                if failure.retry and attempt < len(delays):
                    wait = delays[attempt]
                    attempt += 1
                    notify(progress, {"kind": "waiting", "text": failure.text, "seconds": wait, "attempt": attempt, "of": len(delays)})

                    try:
                        await interruptible(asyncio.sleep(wait), stop)
                    except Stopped:
                        return halted()

                    notify(progress, {"kind": "model"})
                    continue

                trace.append({"kind": "model", "seconds": time.perf_counter() - started, "ok": False})
                return AgentResult(
                    text=f"Paused: {failure.text} Your work is saved, so the run can be resumed from where it stopped.",
                    image=image,
                    steps=steps,
                    stopped_early=True,
                    stop_reason="paused",
                    trace=trace,
                    reason=failure.text,
                    kind=failure.kind,
                )

        trace.append({"kind": "model", "seconds": time.perf_counter() - started, "ok": True, "usage": reply.usage})

        if budget is not None:
            budget.add(reply.usage)

        messages.append({
            "role": "assistant",
            "content": reply.message,
            "tool_calls": reply.tool_calls,
            "raw": reply.raw,
        })
        saved(checkpoint, messages)

        if reply.image:
            image = reply.image

        if not reply.tool_calls:
            return AgentResult(text=reply.message, image=image, steps=steps, trace=trace)

        quiet = 0 if reply.message else quiet + 1

        if reply.message:
            notify(progress, {"kind": "say", "text": reply.message})

        looked = []

        async def run_call(call, repeated):
            """One tool call from start to finish. It never raises: whatever goes wrong comes back as the result the model reads."""
            tool = tool_map.get(call.name)
            began = time.perf_counter()
            picture = None
            look = False
            ok = False

            if tool is None:
                result = f"Error: unknown tool {call.name}"
            elif reason := permissions.check(tool.permission or call.name):
                result = f"Error: permission denied: {reason}"
            elif problem := check_arguments(tool, call.arguments):
                result = f"Error: invalid arguments for {call.name}: {problem}"
            elif repeated:
                result = REPEAT_TEXT
            elif hold is not None and (held := hold(call)):  # a rule of this run says this step may not be taken yet, and why
                result = held
            elif approval_needed(tool, call) and (declined := await refusal(approve, call, stop)):
                result = declined
            else:
                async with gate:
                    notify(progress, {"kind": "tool", "name": call.name, "arguments": call.arguments})

                    async with saving:  # a snapshot is of the whole workspace, so two are never taken at once
                        await hook(before_tool, call, messages)

                    began = time.perf_counter()
                    limit = tool.timeout or tool_timeout
                    try:
                        output = await interruptible(asyncio.wait_for(execute(tool, call.arguments), limit), stop)
                        ok = True
                        if isinstance(output, ToolResult):
                            result = output.text
                            picture = output.image
                            look = [output.image] if output.look and output.image else []
                            look += list(output.views or [])
                        else:
                            result = str(output)
                    except Stopped:
                        result = INTERRUPTED_TEXT
                    except asyncio.TimeoutError:
                        result = f"Error: tool {call.name} timed out after {limit:g} seconds"
                    except Exception as e:
                        result = f"Error: {e}"

            result = fitted(vault.hide(result))  # a secret that got into the output never reaches the model, the feed or the log
            notify(progress, {"kind": "result", "name": call.name, "arguments": call.arguments, "result": result})

            if picture and look:  # a look at a page, passed on so the user can be shown what the agent saw
                notify(progress, {"kind": "look", "name": call.name, "arguments": call.arguments, "text": result, "image": picture})

            return result, ok, time.perf_counter() - began, picture, look

        for group in batches(reply.tool_calls, tool_map):
            repeats = []

            for index, call in enumerate(group):  # the same call twice in one group counts as a repeat too
                repeats.append(stuck(seen, call) or sum(call_key(call) == call_key(other) for other in group[:index]) >= MAX_SAME_RESULT)

            if len(group) == 1:
                outcomes = [await run_call(group[0], repeats[0])]
            else:
                outcomes = await asyncio.gather(*(run_call(call, repeated) for call, repeated in zip(group, repeats)))

            for call, (result, ok, seconds, picture, look) in zip(group, outcomes):
                image = picture or image

                looked.extend(look or [])

                remember(seen, call, result)
                trace.append({"kind": "tool", "name": call.name, "seconds": seconds, "ok": ok})
                steps.append({"tool": call.name, "arguments": call.arguments, "result": result})
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
                saved(checkpoint, messages)

            if stopped():
                return halted()

        if roll_over_due(messages, roll_at):
            if compact(messages, ROLL_OVER_CHARS // 2):  # down to about half the limit, so the next one is a long way off
                trace.append({"kind": "roll_over", "seconds": 0, "ok": True, "chars": size_of(messages)})

            roll_at = next_roll_over(messages)

        if looked and sees(provider):
            messages.append({"role": "user", "content": SCREENSHOT_TEXT, "images": looked})
            saved(checkpoint, messages)
        elif looked:
            messages.append({"role": "user", "content": await told_in_words(looked, stop)})
            saved(checkpoint, messages)

        if checkin_every and quiet >= checkin_every:
            messages.append({"role": "user", "content": CHECKIN_TEXT})
            saved(checkpoint, messages)
            quiet = 0

    return AgentResult(
        text="Stopped: the agent reached its step limit.",
        image=image,
        steps=steps,
        stopped_early=True,
        stop_reason="step_limit",
        trace=trace,
    )
