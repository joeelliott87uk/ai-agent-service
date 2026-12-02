from fastapi import APIRouter
from pydantic import BaseModel
from app.runtime.agents import run_agent

router = APIRouter()

class ChatRequest(BaseModel):
    message: str
    
@router.post("/chat")
async def chat(request: ChatRequest):
    message = request.message
    result = await run_agent(message)

    return {"response": result}