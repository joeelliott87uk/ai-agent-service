from fastapi import APIRouter
from pydantic import BaseModel
from app.runtime.agents import run_agent

router = APIRouter()

class ChatRequest(BaseModel):
    message: str
    history: list[dict] = []

@router.post("/chat")
async def chat(request: ChatRequest):
    text, image = await run_agent(request.message, request.history)

    return {"response": text, "image":image}