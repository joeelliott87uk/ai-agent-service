"""Claude signs its private reasoning against everything that came before it in the conversation, and refuses the whole
request if any of that has changed since. This service changes old messages on purpose: it shortens old tool output on a
long job, and a resumed run can have a different system prompt and tool list. These tests check that the reasoning of
every reply after such a change is left out when the conversation is sent, and that nothing else is."""
import asyncio

import httpx
from anthropic import BadRequestError

from app.providers.anthropic_provider import AnthropicProvider, to_claude_messages
from app.runtime import checkpoints
from app.runtime.loop import KEEP_RECENT, SHRINK_ABOVE, compact
from app.runtime.types import STALE, ToolCall, forget_thinking

BIG = "x" * (SHRINK_ABOVE + 500)


def reply(number, text=None):
    """A model reply as Claude returns it: signed thinking, then a tool call."""
    call = ToolCall(id=f"c{number}", name="read_file", arguments={"path": f"f{number}.py"})

    return {
        "role": "assistant", "content": text, "tool_calls": [call],
        "raw": [
            {"type": "thinking", "thinking": f"thought {number}", "signature": f"sig{number}"},
            {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments},
        ],
    }


def job(steps, output=BIG):
    messages = [{"role": "user", "content": "Scout the repo."}]

    for number in range(steps):
        messages += [reply(number), {"role": "tool", "tool_call_id": f"c{number}", "content": output}]

    return messages


def thinking_sent(messages):
    """The signatures of the thinking blocks that would go to Claude, in order."""
    return [block["signature"] for turn in to_claude_messages(messages) for block in turn["content"] if block.get("type") == "thinking"]


def test_a_conversation_nobody_changed_is_sent_with_all_its_thinking():
    messages = job(3)

    assert thinking_sent(messages) == ["sig0", "sig1", "sig2"]


def test_shortening_old_output_drops_the_thinking_of_every_later_reply_and_keeps_the_rest():
    messages = job(KEEP_RECENT + 3)

    compact(messages)

    shortened = [i for i, m in enumerate(messages) if m["role"] == "tool" and "older output were removed" in m["content"]]
    assert shortened[0] == 2 and len(shortened) == 3  # the three oldest results were cut down

    # reply 0 came before the first change, so its thinking is still good. Everything after the change is sent without
    assert thinking_sent(messages) == ["sig0"]
    assert [bool(m.get(STALE)) for m in messages if m["role"] == "assistant"] == [False] + [True] * (KEEP_RECENT + 2)


def test_the_words_and_tool_calls_of_a_reply_are_still_sent_without_its_thinking():
    messages = job(KEEP_RECENT + 3)
    compact(messages)
    turns = to_claude_messages(messages)
    calls = [block["id"] for turn in turns for block in turn["content"] if block.get("type") == "tool_use"]
    results = [block["tool_use_id"] for turn in turns for block in turn["content"] if block.get("type") == "tool_result"]

    assert calls == results == [f"c{n}" for n in range(KEEP_RECENT + 3)]  # every call still has its result, in order


def test_a_sweep_that_changes_nothing_leaves_every_thought_alone():
    messages = job(KEEP_RECENT + 3, output="short")

    compact(messages)

    assert thinking_sent(messages) == [f"sig{n}" for n in range(KEEP_RECENT + 3)]


def test_replies_made_after_a_sweep_keep_their_thinking():
    messages = job(KEEP_RECENT + 3)
    compact(messages)
    messages += [reply(99), {"role": "tool", "tool_call_id": "c99", "content": "short"}]

    assert thinking_sent(messages) == ["sig0", "sig99"]  # Claude made that reply seeing the conversation as it is now


def test_a_resumed_run_is_sent_without_any_earlier_thinking(session):
    from app.persistence.models import Agent

    agent = Agent(name="Atlas", description="", gender="female", model_id="m", voice_id=None, headshot="", system_prompt="x")
    session.add(agent)
    session.commit()
    engine = session.get_bind()
    run_id = checkpoints.begin_run(engine, agent.id, None, "Scout the repo.")
    checkpoints.Checkpointer(engine, run_id).save(job(2, output="short"))

    messages, _ = checkpoints.resume_state(engine, run_id)

    assert thinking_sent(messages) == []  # its system prompt and tools may have changed, which no signed thought survives
    assert [m["role"] for m in messages] == ["user", "assistant", "tool", "assistant", "tool", "user"]


def test_a_saved_run_remembers_which_thinking_is_stale(session):
    from app.persistence.models import Agent

    agent = Agent(name="Atlas", description="", gender="female", model_id="m", voice_id=None, headshot="", system_prompt="x")
    session.add(agent)
    session.commit()
    messages = job(1, output="short")
    forget_thinking(messages)

    assert checkpoints.decode(checkpoints.encode(messages[1]))[STALE] is True


class Refusing:
    """Stands in for Claude's API: refuses any request that carries thinking, as it does when the signature no longer matches."""

    def __init__(self, always=False):
        self.requests = []
        self.always = always
        self.messages = self

    def stream(self, **request):
        self.requests.append(request)
        client = self

        class Stream:
            async def __aenter__(self):
                carried = any(block.get("type") == "thinking" for turn in request["messages"] for block in turn["content"])

                if carried or client.always:
                    raise BadRequestError(
                        "400 messages.37.content.0: Invalid `signature` in `thinking` block. The block is bound to a different conversation."
                        if not client.always else "400 max_tokens: too large",
                        response=httpx.Response(400, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")), body=None,
                    )

                return self

            async def __aexit__(self, *error):
                return False

            async def get_final_message(self):
                from anthropic.types import Message, TextBlock, Usage

                return Message(
                    id="m", type="message", role="assistant", model="claude-haiku-5-5", content=[TextBlock(type="text", text="Here is the report.")],
                    stop_reason="end_turn", usage=Usage(input_tokens=10, output_tokens=5),
                )

        return Stream()


def provider(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    made = AnthropicProvider()
    made.client = client

    return made


def test_a_refused_thought_is_dropped_and_the_request_sent_once_more(monkeypatch):
    client = Refusing()
    messages = job(2, output="short")

    answer = asyncio.run(provider(client, monkeypatch).complete(messages, []))

    assert answer.message == "Here is the report." and len(client.requests) == 2
    assert thinking_sent(messages) == []  # and the job carries on without it from then on, instead of failing at every step


def test_any_other_refusal_is_not_retried(monkeypatch):
    client = Refusing(always=True)

    try:
        asyncio.run(provider(client, monkeypatch).complete(job(1, output="short"), []))
        raised = False
    except BadRequestError:
        raised = True

    assert raised and len(client.requests) == 1


def test_the_sizes_this_test_relies_on():
    assert len(BIG) > SHRINK_ABOVE
