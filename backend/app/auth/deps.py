from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.auth.sessions import COOKIE, auth_required, user_for
from app.persistence.database import get_session

# The only routes that can be reached without signing in. Everything else, including any route added later, is private
PUBLIC = {"/health", "/auth/status", "/auth/login", "/auth/setup", "/auth/logout"}


def require_user(request: Request, db: Session = Depends(get_session)):
    request.state.user = None

    if not auth_required() or request.url.path in PUBLIC:
        return None

    user = user_for(db, request.cookies.get(COOKIE))

    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")

    request.state.user = user

    return user


def current_user(request: Request):
    """The signed-in user, or None when sign-in is switched off. Routes use this to see only what belongs to that user."""
    return getattr(request.state, "user", None)