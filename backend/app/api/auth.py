import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.passwords import DUMMY_HASH, verify_password
from app.auth.sessions import COOKIE, auth_required, cookie_secure, end_session, session_days, start_session, user_for
from app.auth.users import clean_name, create_user, find_user, has_users
from app.persistence.database import get_session

router = APIRouter()

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
failures = {}  # username and address -> times of recent wrong passwords. In memory: a restart clears it, which is fine


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


def client_address(request):
    return request.client.host if request.client else "unknown"


def setup_allowed(request):
    """The setup page makes the first account, so it only works from the machine itself, and never through a proxy.
    A server uses ADMIN_USERNAME and ADMIN_PASSWORD, or python -m app.auth.cli, instead."""
    forwarded = "x-forwarded-for" in request.headers or "forwarded" in request.headers

    return not forwarded and client_address(request) in ("127.0.0.1", "::1", "localhost", "testclient")


def recent_failures(key):
    cutoff = time.time() - WINDOW_SECONDS
    failures[key] = [moment for moment in failures.get(key, []) if moment > cutoff]

    return failures[key]


def give_cookie(response, token):
    response.set_cookie(
        COOKIE, token, max_age=session_days() * 86_400, httponly=True, samesite="lax", secure=cookie_secure(), path="/",
    )


@router.get("/auth/status")
def status(request: Request, db: Session = Depends(get_session)):
    required = auth_required()
    user = user_for(db, request.cookies.get(COOKIE)) if required else None
    empty = required and not has_users(db)

    return {"required": required, "user": user.username if user else None, "setup_needed": empty, "setup_allowed": empty and setup_allowed(request)}


@router.post("/auth/setup")
def setup(credentials: Credentials, request: Request, response: Response, db: Session = Depends(get_session)):
    if not auth_required():
        raise HTTPException(status_code=409, detail="Sign-in is switched off (AUTH=off).")

    if has_users(db):
        raise HTTPException(status_code=409, detail="An account already exists. Sign in with it.")

    if not setup_allowed(request):
        raise HTTPException(status_code=403, detail="The first account can only be made from the server itself. Use ADMIN_USERNAME and ADMIN_PASSWORD, or python -m app.auth.cli.")

    try:
        user = create_user(db, credentials.username, credentials.password)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    give_cookie(response, start_session(db, user))

    return {"username": user.username}


@router.post("/auth/login")
def login(credentials: Credentials, request: Request, response: Response, db: Session = Depends(get_session)):
    key = f"{clean_name(credentials.username)}|{client_address(request)}"

    if len(recent_failures(key)) >= MAX_FAILURES:
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Wait a few minutes and try again.")

    user = find_user(db, credentials.username)
    correct = verify_password(credentials.password, user.password_hash if user else DUMMY_HASH)

    if user is None or not correct:
        failures[key].append(time.time())

        raise HTTPException(status_code=401, detail="That username and password do not match.")

    failures.pop(key, None)
    give_cookie(response, start_session(db, user))

    return {"username": user.username}


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_session)):
    end_session(db, request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")

    return {"ok": True}