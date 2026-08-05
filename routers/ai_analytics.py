from fastapi import APIRouter
from pydantic import BaseModel
from helpers.gemini_service import process_analytics_query

router = APIRouter()

class ChatRequest(BaseModel):
    question: str
    context: str = "public" # 'public' or 'admin'

@router.post("/chat")
async def chat_with_analytics(req: ChatRequest):
    """
    Unified endpoint for Discovery Chat (public) and Analytics Chat (admin).
    The context string allows us to customize prompt instructions if needed.
    """
    result = process_analytics_query(req.question)
    return result
