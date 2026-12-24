"""How the owner likes the editor in the Code page: its theme, the size of its text and so on. Kept with the owner's
other settings, so it is the same in every window. Nothing here is fixed in code but the defaults for a setting nobody
has changed."""
from sqlalchemy import select

from app.persistence.models import Setting, now

SETTING = "code"
THEMES = ("vs", "vs-dark", "hc-light", "hc-black")  # the themes the editor comes with: light, dark and the two high-contrast ones
DEFAULTS = {"theme": "vs", "font_size": 13, "tab_size": 4, "word_wrap": False, "minimap": True, "autosave": False, "assist_model": "", "suggest": False, "format_on_save": False}


def owned(owner_id):
    return Setting.owner_id.is_(None) if owner_id is None else Setting.owner_id == owner_id


def load(session, owner_id):
    saved = session.scalar(select(Setting).where(owned(owner_id), Setting.name == SETTING))

    return {**DEFAULTS, **{key: value for key, value in (saved.value if saved else {}).items() if key in DEFAULTS}}


def save(session, owner_id, values):
    saved = session.scalar(select(Setting).where(owned(owner_id), Setting.name == SETTING))

    if saved is None:
        saved = Setting(owner_id=owner_id, name=SETTING, value={})
        session.add(saved)

    saved.value = {key: values[key] for key in DEFAULTS if key in values}
    saved.updated_at = now()
    session.commit()

    return load(session, owner_id)
