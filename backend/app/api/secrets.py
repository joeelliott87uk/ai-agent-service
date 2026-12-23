from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import vault

router = APIRouter(prefix="/secrets")


class Value(BaseModel):
    value: str = Field(max_length=vault.MAX_VALUE_CHARS)


@router.get("")
def list_secrets(session: Session = Depends(get_session), user=Depends(current_user)):
    """The names of the secrets of whoever is signed in. A value is never sent back once it is saved."""
    return vault.listed(session, user.id if user else None)


@router.put("/{name}")
def set_secret(name: str, body: Value, session: Session = Depends(get_session), user=Depends(current_user)):
    try:
        vault.save(session, user.id if user else None, name, body.value)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    return vault.listed(session, user.id if user else None)


@router.delete("/{name}")
def delete_secret(name: str, session: Session = Depends(get_session), user=Depends(current_user)):
    if not vault.remove(session, user.id if user else None, name):
        raise HTTPException(status_code=404, detail="There is no secret with that name.")

    return vault.listed(session, user.id if user else None)
