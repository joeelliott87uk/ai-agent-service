from fastapi import APIRouter
from pydantic import BaseModel
from app.runtime.agents import run_agent

router = APIRouter()

class ChatRequest(BaseModel):
    message: str
    history: list[dict] = []

@router.post("/chat")
async def chat(request: ChatRequest):
    result = await run_agent(request.message, request.history)

    return {"response": result.text or "", "image": result.image, "steps": result.steps}