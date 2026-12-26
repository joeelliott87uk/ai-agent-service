"""How the owner likes the editor in the Code page: its theme, the size of its text and so on. Kept with the owner's
other settings, so it is the same in every window. Nothing here is fixed in code but the defaults for a setting nobody
has changed."""
from sqlalchemy import select

from app.persistence.models import Setting, now

SETTING = "code"
# How hard a language's type checker looks, where it has one. "off" is what editors start with: mistakes that are certain
# are still marked (a name that does not exist, a line that cannot be read), and its guesses about types are not. It
# guesses from a library's notes about itself without running anything, and for libraries that make their parts as they
# go (PyTorch's layers are the common case) those guesses mark working code as wrong
CHECKING = ("off", "basic", "standard", "strict")
THEMES = ("vs", "vs-dark", "hc-light", "hc-black")  # the themes the editor comes with: light, dark and the two high-contrast ones
DEFAULTS = {"theme": "vs", "font_size": 13, "tab_size": 4, "word_wrap": False, "minimap": True, "autosave": False, "assist_model": "", "suggest": False, "format_on_save": False, "type_checking": "off"}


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
