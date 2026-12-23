"""Secrets: keys the user enters once, such as a payment provider's test key, for the apps their agents build and run.

A secret reaches a command or a server in the sandbox as an environment variable. The model is told which names exist
and never a value: a value is not in its instructions, and any that turns up in what a tool gives back is replaced
before the model, the feed or the log sees it. Nothing here writes a secret to a file."""
import contextvars
import re
from datetime import datetime, timezone

from sqlalchemy import select

NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
MOST = 50
MAX_VALUE_CHARS = 8_000
SHORTEST_HIDDEN = 6  # a value shorter than this is too likely to match ordinary text, so it cannot be saved
# Names the sandbox sets for itself. A secret may not take one, or it would break every command
RESERVED = {"HOME", "PATH", "VIRTUAL_ENV", "NPM_CONFIG_PREFIX", "PIP_CACHE_DIR", "USER", "SHELL", "PWD"}

# The secrets of the run in progress, by name. Empty outside a run
current = contextvars.ContextVar("secrets", default={})


def table():
    from app.persistence import models  # here, not at the top: the models are still loading when the run loop first needs this file

    return models.Secret


def owned(owner_id):
    return table().owner_id.is_(None) if owner_id is None else table().owner_id == owner_id


def load(session, owner_id):
    """Every secret of one owner, as name -> value. Only ever handed to the sandbox, never to a model."""
    return {row.name: row.value for row in session.scalars(select(table()).where(owned(owner_id)).order_by(table().name)).all()}


def listed(session, owner_id):
    """What may be shown: the names and when each was last set. Never a value, or any part of one."""
    return [{"name": row.name, "updated_at": row.updated_at.isoformat()} for row in session.scalars(select(table()).where(owned(owner_id)).order_by(table().name)).all()]


def check(name, value):
    if not NAME.fullmatch(name or "") or name in RESERVED:
        raise ValueError("A secret's name is capital letters, digits and underscores, starting with a letter, such as STRIPE_SECRET_KEY.")

    if not isinstance(value, str) or not SHORTEST_HIDDEN <= len(value.strip()) <= MAX_VALUE_CHARS or "\x00" in value:
        raise ValueError(f"A secret's value must be between {SHORTEST_HIDDEN} and {MAX_VALUE_CHARS} characters.")

    return name, value.strip()


def save(session, owner_id, name, value):
    name, value = check(name, value)
    row = session.scalar(select(table()).where(owned(owner_id), table().name == name))

    if row is None:
        if len(load(session, owner_id)) >= MOST:
            raise ValueError(f"There can be at most {MOST} secrets.")

        row = table()(owner_id=owner_id, name=name)
        session.add(row)

    row.value, row.updated_at = value, datetime.now(timezone.utc)
    session.commit()


def remove(session, owner_id, name):
    row = session.scalar(select(table()).where(owned(owner_id), table().name == name))

    if row is None:
        return False

    session.delete(row)
    session.commit()

    return True


def names():
    return sorted(current.get())


def hide(text):
    """The text with every secret value replaced by a note of which secret it was. Longer values go first, so one that
    contains another is replaced whole."""
    held = current.get()

    if not held or not isinstance(text, str):
        return text

    for name, value in sorted(held.items(), key=lambda item: -len(item[1])):
        if value and value in text:
            text = text.replace(value, f"[the secret {name}, hidden]")

    return text


def told():
    """What an agent is told about the secrets it can use, or an empty string when there are none."""
    held = names()

    if not held:
        return ""

    return (
        f" These secrets are set as environment variables in every command and server you run: {', '.join(held)}. Use them by name, as your app would in production "
        "(os.environ, process.env). You are never shown their values: one that appears in any output is replaced. Do not print them, and never copy one into a file: "
        "an app reads its secrets from the environment."
    )
