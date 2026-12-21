from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from app.api.v1.dependencies import get_current_member
from app.core.rate_limit import limiter
from app.models.database.foundation import Member
from app.services.llm.deepseek import DeepSeekProvider

router = APIRouter(prefix="/ai", tags=["AI Copilot"])
llm_service = DeepSeekProvider()

class TriageRequest(BaseModel):
    subject: str
    message: str

class DraftReplyRequest(BaseModel):
    subject: str
    conversation_thread: list[str]

class SummarizeRequest(BaseModel):
    conversation_thread: list[str]

@router.post("/triage")
@limiter.limit("5/minute")
async def triage_ticket(
    request: Request,
    req: TriageRequest,
    current_member: Member = Depends(get_current_member)
):
    """Categorizes ticket and detects sentiment and priority suggestion."""
    return await llm_service.triage(req.subject, req.message)

@router.post("/draft")
@limiter.limit("5/minute")
async def draft_ticket_reply(
    request: Request,
    req: DraftReplyRequest,
    current_member: Member = Depends(get_current_member)
):
    """Drafts an agent reply based on conversation history."""
    draft = await llm_service.draft_reply(req.subject, req.conversation_thread)
    return {"suggested_reply": draft}

@router.post("/summarize")
@limiter.limit("5/minute")
async def summarize_thread(
    request: Request,
    req: SummarizeRequest,
    current_member: Member = Depends(get_current_member)
):
    """Summarizes a multi-turn conversation thread."""
    summary = await llm_service.summarize(req.conversation_thread)
    return {"summary": summary}
