from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.media import headshots

router = APIRouter()


class HeadshotRequest(BaseModel):
    mode: Literal["random", "prompt"]
    name: str = ""
    description: str = ""
    gender: Literal["female", "male", "non-binary"] | None = None
    prompt: str = Field(default="", max_length=500)


@router.post("/headshots")
async def create_headshot(request: HeadshotRequest, http_request: Request):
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

    try:
        url = await headshots.generate_headshot_file(prompt)
    except Exception as error:
        print(f"Headshot generation failed: {error}")
        raise HTTPException(status_code=502, detail="Headshot generation failed")

    return {"url": url}