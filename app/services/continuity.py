"""Cross-session and cross-channel conversation continuity service."""
import datetime
from dataclasses import dataclass
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.database.bots import Bot
from app.models.database.continuity import (
    ContactIdentity,
    ContinuityContact,
    ContinuityConversation,
    ContinuityMessage,
)

DEFAULT_SUMMARY_EVERY_N = 6
DEFAULT_HISTORY_LIMIT = 15


@dataclass
class ResolvedTurn:
    contact: ContinuityContact
    identity: ContactIdentity
    conversation: ContinuityConversation
    message: ContinuityMessage
    prior_summary: str | None
    resumed: bool
    should_summarize: bool


async def resolve_conversation(
    db: AsyncSession,
    *,
    org_id: int,
    bot_id: int,
    channel: str,
    external_id: str,
    message_body: str,
    idempotency_key: str | None = None,
    summary_every_n: int = DEFAULT_SUMMARY_EVERY_N,
) -> ResolvedTurn:
    """Resolves or creates a contact + identity + conversation thread safely under concurrency."""
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_id)})
    now = datetime.datetime.now(datetime.timezone.utc)

    # 1. Find or create contact_identity + anonymous contact
    ident_res = await db.execute(
        select(ContactIdentity).where(
            ContactIdentity.org_id == org_id,
            ContactIdentity.channel == channel,
            ContactIdentity.external_id == external_id,
        )
    )
    identity = ident_res.scalar_one_or_none()

    if identity:
        contact = (
            await db.execute(
                select(ContinuityContact)
                .where(ContinuityContact.id == identity.contact_id, ContinuityContact.org_id == org_id)
                .with_for_update()
            )
        ).scalar_one()
    else:
        contact = ContinuityContact(org_id=org_id, name=None)
        db.add(contact)
        await db.flush()
        identity = ContactIdentity(
            org_id=org_id,
            contact_id=contact.id,
            channel=channel,
            external_id=external_id,
            verified_at=None,
        )
        db.add(identity)
        await db.flush()
        # Lock newly created contact row for the remainder of the transaction
        await db.execute(
            select(ContinuityContact.id).where(ContinuityContact.id == contact.id).with_for_update()
        )

    # 2. Load bot settings
    bot = (
        await db.execute(select(Bot).where(Bot.id == bot_id, Bot.org_id == org_id))
    ).scalar_one_or_none()
    memory_enabled = bot.memory_enabled if bot else True
    resume_days = bot.resume_window_days if bot else 7

    # 3. Get contact's latest conversation for this bot
    latest = (
        await db.execute(
            select(ContinuityConversation)
            .where(
                ContinuityConversation.org_id == org_id,
                ContinuityConversation.bot_id == bot_id,
                ContinuityConversation.contact_id == contact.id,
            )
            .order_by(ContinuityConversation.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    resumed = False
    prior_summary: str | None = None
    conversation: ContinuityConversation

    can_resume = False
    if memory_enabled and latest and latest.status != "closed":
        if latest.status == "open":
            can_resume = True
        elif latest.last_message_at is not None:
            age = now - latest.last_message_at
            can_resume = age <= datetime.timedelta(days=resume_days)

    if can_resume and latest is not None:
        conversation = latest
        if conversation.status == "resolved":
            conversation.status = "open"
        conversation.channel = channel
        conversation.last_message_at = now
        resumed = True
    else:
        if memory_enabled and latest and latest.summary:
            prior_summary = latest.summary
        conversation = ContinuityConversation(
            org_id=org_id,
            bot_id=bot_id,
            contact_id=contact.id,
            channel=channel,
            status="open",
            last_message_at=now,
        )
        db.add(conversation)
        await db.flush()

    # 4. Idempotent message append
    if idempotency_key:
        existing_msg = (
            await db.execute(
                select(ContinuityMessage).where(
                    ContinuityMessage.org_id == org_id,
                    ContinuityMessage.conversation_id == conversation.id,
                    ContinuityMessage.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if existing_msg:
            return ResolvedTurn(
                contact=contact,
                identity=identity,
                conversation=conversation,
                message=existing_msg,
                prior_summary=prior_summary,
                resumed=resumed,
                should_summarize=False,
            )

    msg = ContinuityMessage(
        org_id=org_id,
        conversation_id=conversation.id,
        role="visitor",
        channel=channel,
        body=message_body,
        idempotency_key=idempotency_key,
    )
    db.add(msg)
    await db.flush()

    total_msgs = (
        await db.execute(
            select(func.count(ContinuityMessage.id)).where(
                ContinuityMessage.conversation_id == conversation.id,
                ContinuityMessage.org_id == org_id,
            )
        )
    ).scalar() or 0
    should_summarize = bool(memory_enabled and summary_every_n > 0 and total_msgs % summary_every_n == 0)

    return ResolvedTurn(
        contact=contact,
        identity=identity,
        conversation=conversation,
        message=msg,
        prior_summary=prior_summary,
        resumed=resumed,
        should_summarize=should_summarize,
    )


async def build_llm_context(
    db: AsyncSession,
    *,
    org_id: int,
    conversation_id: int,
    bot_id: int,
    prior_summary: str | None = None,
    history_limit: int = DEFAULT_HISTORY_LIMIT,
) -> dict:
    """Builds bounded LLM context: name + last channel + pending issue + rolling summary + last N messages."""
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_id)})
    limit = max(10, min(history_limit, 20))

    bot = (
        await db.execute(select(Bot).where(Bot.id == bot_id, Bot.org_id == org_id))
    ).scalar_one_or_none()
    memory_enabled = bot.memory_enabled if bot else True

    conv = (
        await db.execute(
            select(ContinuityConversation).where(
                ContinuityConversation.id == conversation_id,
                ContinuityConversation.org_id == org_id,
            )
        )
    ).scalar_one_or_none()
    if not conv:
        return {"memoryEnabled": memory_enabled, "messages": []}

    contact = None
    if conv.contact_id:
        contact = (
            await db.execute(
                select(ContinuityContact).where(
                    ContinuityContact.id == conv.contact_id,
                    ContinuityContact.org_id == org_id,
                )
            )
        ).scalar_one_or_none()

    if not memory_enabled:
        last_msg = (
            await db.execute(
                select(ContinuityMessage)
                .where(ContinuityMessage.conversation_id == conv.id, ContinuityMessage.org_id == org_id)
                .order_by(ContinuityMessage.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return {
            "memoryEnabled": False,
            "contactName": contact.name if contact else None,
            "lastChannel": conv.channel,
            "pendingIssue": None,
            "summary": None,
            "messages": [{"role": last_msg.role, "channel": last_msg.channel, "body": last_msg.body}] if last_msg else [],
        }

    recent_desc = (
        await db.execute(
            select(ContinuityMessage)
            .where(ContinuityMessage.conversation_id == conv.id, ContinuityMessage.org_id == org_id)
            .order_by(ContinuityMessage.id.desc())
            .limit(limit)
        )
    ).scalars().all()
    recent = list(reversed(recent_desc))

    return {
        "memoryEnabled": True,
        "contactName": contact.name if contact else None,
        "lastChannel": conv.channel,
        "pendingIssue": conv.status if conv.status != "closed" else None,
        "summary": conv.summary or prior_summary,
        "messages": [{"role": m.role, "channel": m.channel, "body": m.body} for m in recent],
    }


async def regenerate_rolling_summary(
    db: AsyncSession,
    *,
    org_id: int,
    conversation_id: int,
) -> str | None:
    """Regenerates and persists a concise rolling summary for the conversation."""
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_id)})
    conv = (
        await db.execute(
            select(ContinuityConversation).where(
                ContinuityConversation.id == conversation_id,
                ContinuityConversation.org_id == org_id,
            )
        )
    ).scalar_one_or_none()
    if not conv:
        return None

    recent = (
        await db.execute(
            select(ContinuityMessage)
            .where(ContinuityMessage.conversation_id == conv.id, ContinuityMessage.org_id == org_id)
            .order_by(ContinuityMessage.id.desc())
            .limit(12)
        )
    ).scalars().all()
    if not recent:
        return None

    lines = [f"{m.role}({m.channel}): {m.body[:120]}" for m in reversed(recent)]
    summary_text = " | ".join(lines)[:1500]
    conv.summary = summary_text
    conv.summary_updated_at = datetime.datetime.now(datetime.timezone.utc)
    await db.flush()
    return summary_text
