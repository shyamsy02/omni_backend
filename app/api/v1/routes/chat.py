import asyncio
import json
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, EmailStr
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.dependencies import get_current_member, get_db
from app.core.config import settings
from app.models.database.chat import ChatSession, ChatMessage
from app.models.database.foundation import Member, Organization
from app.tasks.email_tasks import publish_event

router = APIRouter(prefix="/chat", tags=["Live Chat & Realtime SSE"])

class StartSessionRequest(BaseModel):
    org_slug: str
    visitor_name: str | None = None
    visitor_email: EmailStr | None = None

class SendMessageRequest(BaseModel):
    content: str

@router.post("/sessions", status_code=status.HTTP_201_CREATED)
async def start_chat_session(req: StartSessionRequest, db: AsyncSession = Depends(get_db)):
    """Visitor endpoint to initialize a new live chat session."""
    org = (await db.execute(select(Organization).where(Organization.slug == req.org_slug.lower()))).scalar_one_or_none()
    if not org or not org.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")

    session = ChatSession(
        org_id=org.id,
        visitor_name=req.visitor_name,
        visitor_email=str(req.visitor_email) if req.visitor_email else None,
        status="active"
    )
    db.add(session)
    await db.flush()

    publish_event(org.id, "chat.session_started", {
        "session_public_id": str(session.public_id),
        "visitor_name": session.visitor_name
    })

    return {
        "public_id": str(session.public_id),
        "status": session.status,
        "created_at": session.created_at
    }

@router.post("/sessions/{public_id}/messages", status_code=status.HTTP_201_CREATED)
async def send_chat_message(
    public_id: uuid.UUID,
    req: SendMessageRequest,
    db: AsyncSession = Depends(get_db)
):
    """Sends a message in an active chat session."""
    session = (await db.execute(select(ChatSession).where(ChatSession.public_id == public_id))).scalar_one_or_none()
    if not session or session.status == "closed":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found or closed")

    msg = ChatMessage(
        org_id=session.org_id,
        session_id=session.id,
        sender_type="visitor",
        content=req.content
    )
    db.add(msg)
    await db.flush()

    publish_event(session.org_id, "chat.message_sent", {
        "session_public_id": str(session.public_id),
        "message_public_id": str(msg.public_id),
        "sender_type": "visitor",
        "content": msg.content
    })

    return {
        "public_id": str(msg.public_id),
        "sender_type": msg.sender_type,
        "content": msg.content,
        "created_at": msg.created_at
    }

@router.get("/sessions/{public_id}/stream")
async def chat_sse_stream(public_id: uuid.UUID, request: Request, db: AsyncSession = Depends(get_db)):
    """Server-Sent Events (SSE) live message stream subscribed to Redis Pub/Sub."""
    session = (await db.execute(select(ChatSession).where(ChatSession.public_id == public_id))).scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found")

    org_id = session.org_id

    async def event_generator():
        r = aioredis.from_url(settings.REDIS_CACHE_URL, decode_responses=True)
        pubsub = r.pubsub()
        channel = f"org:{org_id}:events"
        await pubsub.subscribe(channel)

        try:
            # Yield initial connection heartbeat
            yield f"event: connected\ndata: {json.dumps({'status': 'stream_active'})}\n\n"

            while True:
                if await request.is_disconnected():
                    break

                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message and message.get("type") == "message":
                    data = message.get("data")
                    yield f"event: message\ndata: {data}\n\n"

                await asyncio.sleep(0.1)
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()
            await r.aclose()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"  # Disable Nginx buffering
        }
    )
