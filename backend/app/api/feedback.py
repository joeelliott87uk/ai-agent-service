from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import message_for
from app.persistence.database import get_session

router = APIRouter()


class Feedback(BaseModel):
    value: Literal["up", "down"] | None = None  # None takes a rating back


@router.put("/messages/{message_id}/feedback")
def rate_message(message_id: int, feedback: Feedback, session: Session = Depends(get_session), user=Depends(current_user)):
    message = message_for(session, message_id, user)

    if message.role != "assistant":
        raise HTTPException(status_code=404, detail="Message not found")

    message.feedback = feedback.value
    session.commit()

    return {"id": message.id, "feedback": message.feedback}