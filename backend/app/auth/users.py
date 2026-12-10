import logging
import os

from sqlalchemy import func, select

from app.auth.owners import claim_unowned
from app.auth.passwords import check_length, hash_password
from app.auth.sessions import end_all_sessions, prune_sessions
from app.persistence.models import User

LOG = logging.getLogger("uvicorn.error")


def clean_name(username):
    return " ".join(str(username or "").split()).lower()


def has_users(db):
    return bool(db.scalar(select(func.count()).select_from(User)))


def find_user(db, username):
    return db.scalar(select(User).where(User.username == clean_name(username)))


def create_user(db, username, password):
    name = clean_name(username)

    if not name:
        raise ValueError("A username is needed.")

    check_length(password)

    if find_user(db, name) is not None:
        raise ValueError("That username is taken.")

    user = User(username=name, password_hash=hash_password(password))
    db.add(user)
    db.commit()
    claim_unowned(db)

    return user


def set_password(db, user, password):
    check_length(password)
    user.password_hash = hash_password(password)
    db.commit()
    end_all_sessions(db, user)


def prepare_accounts(db):
    """Run at startup. Clears old sign-ins, and when no account exists yet, makes one from ADMIN_USERNAME and ADMIN_PASSWORD,
    which is how a server gets its first account without the setup page being open to the internet."""
    prune_sessions(db)
    claim_unowned(db)
    name, password = os.getenv("ADMIN_USERNAME"), os.getenv("ADMIN_PASSWORD")

    if has_users(db) or not name or not password:
        return

    try:
        create_user(db, name, password)
        LOG.info("Created the account %s from ADMIN_USERNAME and ADMIN_PASSWORD. Remove ADMIN_PASSWORD from .env now.", clean_name(name))
    except ValueError as error:
        LOG.warning("Could not create the account from ADMIN_USERNAME and ADMIN_PASSWORD: %s", error)