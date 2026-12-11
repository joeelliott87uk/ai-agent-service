from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.media import headshots
from app.persistence.database import get_session
from app.runtime import ledger

router = APIRouter()


class HeadshotRequest(BaseModel):
    mode: Literal["random", "prompt"]
    name: str = ""
    description: str = ""
    gender: Literal["female", "male", "non-binary"] | None = None
    prompt: str = Field(default="", max_length=500)


@router.post("/headshots")
async def create_headshot(request: HeadshotRequest, http_request: Request, session: Session = Depends(get_session), user=Depends(current_user)):
    if request.mode == "random":
        if not request.name.strip() or request.gender is None:
            raise HTTPException(status_code=422, detail="Random headshots need a name and a gender")
        prompt = headshots.build_random_prompt(request.name.strip(), request.description, request.gender)
    else:
        if not request.prompt.strip():
            raise HTTPException(status_code=422, detail="Describe the headshot you want")
        prompt = headshots.build_user_prompt(request.prompt)

    if not headshots.limiter.allow(headshots.client_key(http_request)):
        raise HTTPException(status_code=429, detail="Too many headshots generated. Try again later.")

    # A headshot is made outside any run, so what it costs goes in the ledger, against whoever asked for it
    with ledger.metered(headshots.IMAGE_MODEL) as spend:
        try:
            url = await headshots.generate_headshot_file(prompt)
        except Exception as error:
            print(f"Headshot generation failed: {error}")
            raise HTTPException(status_code=502, detail="Headshot generation failed")
        finally:
            if spend.spent > 0:
                ledger.record(session, ledger.HEADSHOT, spend, owner_id=user.id if user else None)

    return {"url": url}