from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel
from typing import Optional
from helpers.gemini_service import process_analytics_query, perform_web_search
from helpers.db_connector import check_is_sandbox

router = APIRouter()
from rate_limit import limiter

class ChatRequest(BaseModel):
    question: str
    context: str = "public" # 'public' or 'admin'
    is_search_confirmation: Optional[bool] = False
    team_id: Optional[str] = None
    user_id: Optional[str] = None
    page_context: Optional[dict] = None

@router.post("/chat")
@limiter.limit("5/minute")
async def chat_with_analytics(request: Request, req: ChatRequest):
    """
    Unified endpoint for Discovery Chat (public) and Analytics Chat (admin).
    The context string allows us to customize prompt instructions if needed.
    """
    if check_is_sandbox(team_id=req.team_id, header_flag=request.headers.get("x-is-sandbox")):
        raise HTTPException(status_code=403, detail="AI Chat services are disabled in Sandbox mode to conserve LLM resources.")

    if req.is_search_confirmation:
        return perform_web_search(req.question)
        
    result = process_analytics_query(req.question, team_id=req.team_id, user_id=req.user_id, page_context=req.page_context)
    return result
