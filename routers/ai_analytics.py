from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional
from helpers.gemini_service import process_analytics_query, perform_web_search

router = APIRouter()

class ChatRequest(BaseModel):
    question: str
    context: str = "public" # 'public' or 'admin'
    is_search_confirmation: Optional[bool] = False
    team_id: Optional[str] = None
    user_id: Optional[str] = None
    page_context: Optional[dict] = None

@router.post("/chat")
async def chat_with_analytics(req: ChatRequest):
    """
    Unified endpoint for Discovery Chat (public) and Analytics Chat (admin).
    The context string allows us to customize prompt instructions if needed.
    """
    if req.is_search_confirmation:
        return perform_web_search(req.question)
        
    result = process_analytics_query(req.question, team_id=req.team_id, user_id=req.user_id, page_context=req.page_context)
    return result
