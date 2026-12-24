"""A model's help inside the editor: a suggestion for what comes next as the owner types, and a rewrite of the lines
they have selected, done where they stand. Both are one question to one model and nothing more: no tools, no job, no
agent. The model is whichever one the owner chose in the editor's settings, from any provider, and with none chosen
neither is offered. What each question cost is written down with everything else that is spent.

The model is shown only what is in the file near the cursor, cut to a size worth sending."""
import logging

from app.providers import registry
from app.runtime import ledger

LOG = logging.getLogger("uvicorn.error")

COMPLETION = "code_completion"  # what the spend is written down as
EDIT = "code_edit"
BEFORE_CHARS = 6000  # how much of the file above the cursor is sent
AFTER_CHARS = 1500  # and how much below it
MOST_SUGGESTED = 2000  # a longer suggestion is cut
MOST_SELECTED = 40_000

COMPLETE_SYSTEM = (
    "You complete code and text in an editor. You are given the file's path, what comes before the cursor and what comes after it. "
    "Reply with only the text to insert at the cursor: no explanation, no code fences, nothing that is already there. "
    "Finish the line or the block the writer is in the middle of, in the style of the file, and stop. "
    "When nothing useful can be added, reply with nothing at all."
)
EDIT_SYSTEM = (
    "You rewrite a selection in an editor as the writer asks. You are given the file's path, what comes before the selection, the selection and what comes after it. "
    "Reply with only the text that replaces the selection: no explanation and no code fences. Keep its indentation and the style of the file, and change nothing the writer did not ask for."
)


class Refused(ValueError):
    pass


def unfenced(text):
    """A reply with the code fence taken off, for a model that wraps what it writes whatever it is told."""
    lines = text.split("\n")

    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1])

    return text


def without_overlap(suggested, after):
    """A suggestion without the end of it that is already in the file after the cursor, which a model often repeats."""
    following = after.lstrip("\n")

    for size in range(min(len(suggested), len(following)), 3, -1):
        if suggested.endswith(following[:size]):
            return suggested[:-size]

    return suggested


async def asked(session, model_id, system, question, what, owner_id):
    """One question to the chosen model, with what it cost written down. Returns its words."""
    if not model_id:
        raise Refused("No model is chosen for this. Choose one in the editor's settings.")

    try:
        provider = await registry.get_provider(model_id)
    except ValueError:
        raise Refused(f"{model_id} is not a model this app can reach now. Choose another in the editor's settings.")

    with ledger.metered(model_id) as spend:
        try:
            reply = await provider.complete([{"role": "user", "content": question}], [], system=system)
        except Exception as error:
            LOG.warning("A model could not answer in the editor: %s", error)
            raise Refused(f"{model_id} could not answer: {error}")

        if reply.usage:
            spend.add(reply.usage)

    ledger.record(session, what, spend, owner_id=owner_id)

    return reply.message or ""


async def complete(session, model_id, path, before, after, owner_id=None):
    """What a model would write next at the cursor. Empty when it has nothing to add."""
    question = f"File: {path}\n\n<before_cursor>\n{before[-BEFORE_CHARS:]}</before_cursor>\n<after_cursor>\n{after[:AFTER_CHARS]}</after_cursor>"
    text = unfenced(await asked(session, model_id, COMPLETE_SYSTEM, question, COMPLETION, owner_id))

    return without_overlap(text, after)[:MOST_SUGGESTED].rstrip(" \t") if text.strip() else ""


async def edit(session, model_id, path, before, selected, after, instruction, owner_id=None):
    """The selection rewritten as the owner asked."""
    if not instruction.strip():
        raise Refused("Say what should change.")

    if len(selected) > MOST_SELECTED:
        raise Refused("That is too much to rewrite in one go. Select less, or ask an agent.")

    question = (
        f"File: {path}\n\nWhat to do: {instruction.strip()}\n\n<before_selection>\n{before[-BEFORE_CHARS:]}</before_selection>\n"
        f"<selection>\n{selected}</selection>\n<after_selection>\n{after[:AFTER_CHARS]}</after_selection>"
    )
    text = unfenced(await asked(session, model_id, EDIT_SYSTEM, question, EDIT, owner_id))

    if not text.strip() and selected.strip():
        raise Refused("The model sent back nothing, so nothing was changed.")

    return text if not selected.endswith("\n") or text.endswith("\n") else text + "\n"
