"""Unified continuity inbox & timeline API routes."""
import datetime
from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_member, get_db
from app.core.security import decode_jwt_token
from app.models.database.bots import Bot
from app.models.database.continuity import (
    ContactIdentity,
    ContinuityContact,
    ContinuityConversation,
    ContinuityMessage,
)
from app.models.database.foundation import AuditLog, Member, Organization
from app.services.continuity import resolve_conversation
from app.services.identity import mask_phone

router = APIRouter(prefix="/continuity", tags=["Continuity Inbox"])
_widget_bearer = HTTPBearer(auto_error=False)


class AgentReplyRequest(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class MergeContactsRequest(BaseModel):
    sourceContactId: int = Field(gt=0)
    targetContactId: int = Field(gt=0)


class WidgetSyncRequest(BaseModel):
    visitorId: str = Field(min_length=1, max_length=120)
    role: str = Field(pattern="^(visitor|bot)$")
    body: str = Field(min_length=1, max_length=4000)
    idempotencyKey: str | None = Field(default=None, max_length=120)
    botId: int | None = Field(default=None, gt=0)


@router.get("/inbox")
async def list_unified_inbox(
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    """Returns conversations grouped/enriched with contact name, masked phone, and verified badge."""
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(current_member.org_id)})

    convs = (
        await db.execute(
            select(ContinuityConversation)
            .where(ContinuityConversation.org_id == current_member.org_id)
            .order_by(ContinuityConversation.last_message_at.desc().nullslast(), ContinuityConversation.id.desc())
            .limit(100)
        )
    ).scalars().all()

    contact_ids = {c.contact_id for c in convs if c.contact_id is not None}
    contacts_map: dict[int, ContinuityContact] = {}
    verified_contacts: set[int] = set()

    if contact_ids:
        c_rows = (
            await db.execute(
                select(ContinuityContact).where(
                    ContinuityContact.org_id == current_member.org_id,
                    ContinuityContact.id.in_(contact_ids),
                    ContinuityContact.deleted_at.is_(None),
                )
            )
        ).scalars().all()
        contacts_map = {c.id: c for c in c_rows}

        id_rows = (
            await db.execute(
                select(ContactIdentity.contact_id).where(
                    ContactIdentity.org_id == current_member.org_id,
                    ContactIdentity.contact_id.in_(contact_ids),
                    ContactIdentity.verified_at.is_not(None),
                )
            )
        ).scalars().all()
        verified_contacts = set(id_rows)

    items = []
    for conv in convs:
        contact = contacts_map.get(conv.contact_id) if conv.contact_id else None
        items.append({
            "id": conv.id,
            "contactId": conv.contact_id,
            "contactName": (contact.name if contact and contact.name else None) or f"Visitor #{conv.id}",
            "maskedPhone": mask_phone(contact.phone_e164) if contact else None,
            "verified": bool(conv.contact_id and conv.contact_id in verified_contacts),
            "channel": conv.channel,
            "status": conv.status,
            "summary": conv.summary,
            "lastMessageAt": conv.last_message_at.isoformat() if conv.last_message_at else conv.created_at.isoformat(),
        })

    return {"conversations": items}


@router.get("/conversations/{conv_id}/messages")
async def get_conversation_messages(
    conv_id: int,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(current_member.org_id)})
    conv = (
        await db.execute(
            select(ContinuityConversation).where(
                ContinuityConversation.id == conv_id,
                ContinuityConversation.org_id == current_member.org_id,
            )
        )
    ).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    msgs = (
        await db.execute(
            select(ContinuityMessage)
            .where(
                ContinuityMessage.conversation_id == conv.id,
                ContinuityMessage.org_id == current_member.org_id,
            )
            .order_by(ContinuityMessage.id.asc())
            .limit(200)
        )
    ).scalars().all()

    return {
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "channel": m.channel,
                "body": m.body,
                "createdAt": m.created_at.isoformat(),
            }
            for m in msgs
        ]
    }


@router.post("/conversations/{conv_id}/reply", status_code=201)
async def send_agent_reply(
    conv_id: int,
    req: AgentReplyRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    """Agent replies default to the contact's last active channel."""
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(current_member.org_id)})
    conv = (
        await db.execute(
            select(ContinuityConversation).where(
                ContinuityConversation.id == conv_id,
                ContinuityConversation.org_id == current_member.org_id,
            )
        )
    ).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    now = datetime.datetime.now(datetime.timezone.utc)
    msg = ContinuityMessage(
        org_id=current_member.org_id,
        conversation_id=conv.id,
        role="agent",
        channel=conv.channel,
        body=req.body.strip(),
    )
    conv.last_message_at = now
    db.add(msg)
    await db.flush()
    return {
        "message": {
            "id": msg.id,
            "role": msg.role,
            "channel": msg.channel,
            "body": msg.body,
            "createdAt": msg.created_at.isoformat(),
        }
    }


def _require_admin(member: Member) -> None:
    if member.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Admin or owner role required")


@router.post("/contacts/merge")
async def merge_contacts(
    req: MergeContactsRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    """Merge source contact into target contact, moving identities and conversations, and write an audit log."""
    _require_admin(current_member)
    if req.sourceContactId == req.targetContactId:
        raise HTTPException(status_code=400, detail="Source and target contacts must differ")

    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(current_member.org_id)})

    source = (
        await db.execute(
            select(ContinuityContact).where(
                ContinuityContact.id == req.sourceContactId,
                ContinuityContact.org_id == current_member.org_id,
                ContinuityContact.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    target = (
        await db.execute(
            select(ContinuityContact).where(
                ContinuityContact.id == req.targetContactId,
                ContinuityContact.org_id == current_member.org_id,
                ContinuityContact.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if not source or not target:
        raise HTTPException(status_code=404, detail="Contact not found")

    identities = (
        await db.execute(
            select(ContactIdentity).where(
                ContactIdentity.org_id == current_member.org_id,
                ContactIdentity.contact_id == source.id,
            )
        )
    ).scalars().all()
    for ident in identities:
        ident.contact_id = target.id

    convs = (
        await db.execute(
            select(ContinuityConversation).where(
                ContinuityConversation.org_id == current_member.org_id,
                ContinuityConversation.contact_id == source.id,
            )
        )
    ).scalars().all()
    for conv in convs:
        conv.contact_id = target.id

    if not target.name and source.name:
        target.name = source.name
    if not target.email and source.email:
        target.email = source.email
    if not target.phone_e164 and source.phone_e164:
        target.phone_e164 = source.phone_e164
        source.phone_e164 = None

    now = datetime.datetime.now(datetime.timezone.utc)
    source.deleted_at = now

    db.add(
        AuditLog(
            org_id=current_member.org_id,
            actor_id=current_member.id,
            action="continuity.contact.merge",
            entity_type="continuity_contact",
            entity_id=str(target.id),
            meta={
                "source_contact_id": source.id,
                "target_contact_id": target.id,
                "moved_identities": len(identities),
                "moved_conversations": len(convs),
            },
        )
    )
    await db.flush()
    return {
        "ok": True,
        "targetContactId": target.id,
        "movedIdentities": len(identities),
        "movedConversations": len(convs),
    }


@router.delete("/contacts/{contact_id}")
async def delete_contact_on_request(
    contact_id: int,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db),
):
    """Soft-delete a contact on request, scrubbing PII and writing an audit log."""
    _require_admin(current_member)
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(current_member.org_id)})

    contact = (
        await db.execute(
            select(ContinuityContact).where(
                ContinuityContact.id == contact_id,
                ContinuityContact.org_id == current_member.org_id,
                ContinuityContact.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")

    contact.deleted_at = datetime.datetime.now(datetime.timezone.utc)
    contact.name = None
    contact.phone_e164 = None
    contact.email = None

    db.add(
        AuditLog(
            org_id=current_member.org_id,
            actor_id=current_member.id,
            action="continuity.contact.delete",
            entity_type="continuity_contact",
            entity_id=str(contact.id),
            meta={"contact_id": contact.id},
        )
    )
    await db.flush()
    return {"ok": True, "deletedContactId": contact.id}


@router.post("/widget-sync", status_code=201)
async def sync_widget_message(
    req: WidgetSyncRequest,
    auth: HTTPAuthorizationCredentials | None = Security(_widget_bearer),
    db: AsyncSession = Depends(get_db),
):
    """Syncs a web widget visitor or bot turn into the unified continuity tables."""
    if not auth or not auth.credentials:
        raise HTTPException(status_code=401, detail="Missing service token")
    try:
        payload = decode_jwt_token(auth.credentials)
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid service token")

    if payload.get("service") != "widget" or not (payload.get("org_slug") or payload.get("org_id")):
        raise HTTPException(status_code=403, detail="Invalid service scope")

    if payload.get("org_slug"):
        org_slug = str(payload["org_slug"])
        org = (await db.execute(select(Organization).where(Organization.slug == org_slug))).scalar_one_or_none()
        if not org:
            org = Organization(name=org_slug, slug=org_slug)
            db.add(org)
            await db.flush()
        org_id = org.id
    else:
        org_id = int(payload["org_id"])
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_id)})

    bot_query = select(Bot).where(Bot.org_id == org_id)
    if req.botId is not None:
        bot_query = bot_query.where(Bot.id == req.botId)
    else:
        bot_query = bot_query.order_by(Bot.is_active.desc(), Bot.id.desc())
    bot = (await db.execute(bot_query.limit(1))).scalar_one_or_none()

    if not bot:
        bot = Bot(org_id=org_id, name="Web Widget Bot", is_active=True)
        db.add(bot)
        await db.flush()

    if req.role == "visitor":
        turn = await resolve_conversation(
            db,
            org_id=org_id,
            bot_id=bot.id,
            channel="web",
            external_id=req.visitorId.strip(),
            message_body=req.body.strip(),
            idempotency_key=req.idempotencyKey,
        )
        return {"ok": True, "conversationId": turn.conversation.id, "messageId": turn.message.id}

    # Bot reply: attach to the latest open/active conversation for this visitor
    ident = (
        await db.execute(
            select(ContactIdentity).where(
                ContactIdentity.org_id == org_id,
                ContactIdentity.channel == "web",
                ContactIdentity.external_id == req.visitorId.strip(),
            )
        )
    ).scalar_one_or_none()
    if not ident:
        raise HTTPException(status_code=404, detail="Visitor identity not found")

    conv = (
        await db.execute(
            select(ContinuityConversation)
            .where(
                ContinuityConversation.org_id == org_id,
                ContinuityConversation.contact_id == ident.contact_id,
                ContinuityConversation.bot_id == bot.id,
            )
            .order_by(ContinuityConversation.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    now = datetime.datetime.now(datetime.timezone.utc)
    msg = ContinuityMessage(
        org_id=org_id,
        conversation_id=conv.id,
        role="bot",
        channel="web",
        body=req.body.strip(),
        idempotency_key=req.idempotencyKey,
    )
    conv.last_message_at = now
    db.add(msg)
    await db.flush()
    return {"ok": True, "conversationId": conv.id, "messageId": msg.id}
