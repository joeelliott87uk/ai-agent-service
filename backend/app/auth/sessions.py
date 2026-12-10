import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from app.persistence.models import User, UserSession

COOKIE = "session"


def off(name, default="on"):
    return (os.getenv(name) or default).strip().lower() in ("off", "0", "false", "no")


def auth_required():
    """Everything needs a signed-in user unless AUTH=off, which is for working alone on your own machine."""
    return not off("AUTH")


def cookie_secure():
    """Set COOKIE_SECURE=on once the site is served over https, so the browser never sends the cookie in the clear."""
    return not off("COOKIE_SECURE", "off")


def session_days():
    try:
        return max(1, int(os.getenv("SESSION_DAYS") or 30))
    except ValueError:
        return 30


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def utc(moment):
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def start_session(db, user):
    """A new sign-in. Only a hash of the token is kept, so a copy of the database cannot be used to sign in."""
    token = secrets.token_urlsafe(32)
    db.add(UserSession(user_id=user.id, token_hash=token_hash(token), expires_at=datetime.now(timezone.utc) + timedelta(days=session_days())))
    db.commit()

    return token


def user_for(db, token):
    if not token:
        return None

    found = db.scalar(select(UserSession).where(UserSession.token_hash == token_hash(token)))

    if found is None:
        return None

    if utc(found.expires_at) <= datetime.now(timezone.utc):
        db.delete(found)
        db.commit()

        return None

    return db.get(User, found.user_id)


def end_session(db, token):
    if token:
        db.execute(delete(UserSession).where(UserSession.token_hash == token_hash(token)))
        db.commit()


def end_all_sessions(db, user):
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))
    db.commit()


def prune_sessions(db):
    db.execute(delete(UserSession).where(UserSession.expires_at <= datetime.now(timezone.utc)))
    db.commit()