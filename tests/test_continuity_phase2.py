import asyncio
import datetime
import pytest
from sqlalchemy import select, text

from app.db.session import AsyncSessionLocal
from app.models.database.bots import Bot
from app.models.database.continuity import ContactIdentity, ContinuityContact, ContinuityConversation
from app.models.database.foundation import Organization
from app.services.continuity import (
    build_llm_context,
    regenerate_rolling_summary,
    resolve_conversation,
)


async def _seed_org_and_bot(db, *, org_id_hint: int, memory_enabled: bool = True, resume_days: int = 7):
    org = Organization(name=f"Org {org_id_hint}", slug=f"org-{org_id_hint}-{datetime.datetime.now().timestamp()}")
    db.add(org)
    await db.flush()
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org.id)})
    bot = Bot(
        org_id=org.id,
        name="Test Bot",
        memory_enabled=memory_enabled,
        resume_window_days=resume_days,
        require_otp_for_linking=True,
    )
    db.add(bot)
    await db.flush()
    return org, bot


@pytest.mark.asyncio
async def test_resume_inside_and_outside_window_and_closed_threads():
    async with AsyncSessionLocal() as db:
        org, bot = await _seed_org_and_bot(db, org_id_hint=201, resume_days=7)

        # 1. First turn opens thread
        t1 = await resolve_conversation(
            db, org_id=org.id, bot_id=bot.id, channel="web", external_id="v_100", message_body="Hello"
        )
        assert t1.resumed is False

        # 2. Second turn while open -> resumes same thread
        t2 = await resolve_conversation(
            db, org_id=org.id, bot_id=bot.id, channel="web", external_id="v_100", message_body="Order status?"
        )
        assert t2.resumed is True
        assert t2.conversation.id == t1.conversation.id

        # 3. Resolved within 7 days -> resumes and reopens
        t2.conversation.status = "resolved"
        t2.conversation.last_message_at = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=2)
        await db.flush()
        t3 = await resolve_conversation(
            db, org_id=org.id, bot_id=bot.id, channel="web", external_id="v_100", message_body="Back again"
        )
        assert t3.resumed is True
        assert t3.conversation.id == t1.conversation.id
        assert t3.conversation.status == "open"

        # 4. Resolved outside 7 days -> opens new thread & carries summary
        t3.conversation.status = "resolved"
        t3.conversation.summary = "Customer asked about order #1042"
        t3.conversation.last_message_at = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=10)
        await db.flush()
        t4 = await resolve_conversation(
            db, org_id=org.id, bot_id=bot.id, channel="web", external_id="v_100", message_body="New question"
        )
        assert t4.resumed is False
        assert t4.conversation.id != t1.conversation.id
        assert t4.prior_summary == "Customer asked about order #1042"

        # 5. Closed thread -> opens new thread
        t4.conversation.status = "closed"
        await db.flush()
        t5 = await resolve_conversation(
            db, org_id=org.id, bot_id=bot.id, channel="web", external_id="v_100", message_body="After close"
        )
        assert t5.resumed is False
        assert t5.conversation.id != t4.conversation.id

        await db.rollback()


@pytest.mark.asyncio
async def test_memory_disabled_and_bounded_context_and_summary():
    async with AsyncSessionLocal() as db:
        org, bot_mem = await _seed_org_and_bot(db, org_id_hint=202, memory_enabled=True)
        org_nomem, bot_nomem = await _seed_org_and_bot(db, org_id_hint=203, memory_enabled=False)

        # Create 20 messages on bot_mem; context must cap to 12
        last_turn = None
        for i in range(20):
            last_turn = await resolve_conversation(
                db,
                org_id=org.id,
                bot_id=bot_mem.id,
                channel="web",
                external_id="v_cap",
                message_body=f"msg {i}",
                summary_every_n=6,
            )
        assert last_turn is not None
        summary = await regenerate_rolling_summary(db, org_id=org.id, conversation_id=last_turn.conversation.id)
        assert summary is not None

        ctx = await build_llm_context(
            db, org_id=org.id, conversation_id=last_turn.conversation.id, bot_id=bot_mem.id, history_limit=12
        )
        assert ctx["memoryEnabled"] is True
        assert len(ctx["messages"]) == 12
        assert ctx["messages"][-1]["body"] == "msg 19"

        # memory_enabled = False never resumes
        a1 = await resolve_conversation(
            db, org_id=org_nomem.id, bot_id=bot_nomem.id, channel="web", external_id="v_off", message_body="one"
        )
        a2 = await resolve_conversation(
            db, org_id=org_nomem.id, bot_id=bot_nomem.id, channel="web", external_id="v_off", message_body="two"
        )
        assert a2.conversation.id != a1.conversation.id

        await db.rollback()


@pytest.mark.asyncio
async def test_concurrent_messages_from_two_channels_create_one_thread():
    # Setup committed contact with 2 linked identities in separate test org, then run 2 concurrent sessions
    async with AsyncSessionLocal() as db:
        org = Organization(name="ConcOrg", slug=f"conc-{datetime.datetime.now().timestamp()}")
        db.add(org)
        await db.flush()
        await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org.id)})
        bot = Bot(org_id=org.id, name="Conc Bot", memory_enabled=True, resume_window_days=7)
        db.add(bot)
        await db.flush()
        contact = ContinuityContact(org_id=org.id, name="Sam")
        db.add(contact)
        await db.flush()
        db.add_all([
            ContactIdentity(org_id=org.id, contact_id=contact.id, channel="web", external_id="v_conc"),
            ContactIdentity(org_id=org.id, contact_id=contact.id, channel="whatsapp", external_id="+919811112222"),
        ])
        await db.commit()
        org_id, bot_id, contact_id = org.id, bot.id, contact.id

    async def send_one(ch: str, ext: str, text_body: str):
        async with AsyncSessionLocal() as s:
            turn = await resolve_conversation(
                s, org_id=org_id, bot_id=bot_id, channel=ch, external_id=ext, message_body=text_body
            )
            await s.commit()
            return turn.conversation.id

    c_web, c_wa = await asyncio.gather(
        send_one("web", "v_conc", "Hi from web"),
        send_one("whatsapp", "+919811112222", "Hi from wa"),
    )
    assert c_web == c_wa

    # Cleanup
    async with AsyncSessionLocal() as db:
        await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_id)})
        convs = (await db.execute(select(ContinuityConversation).where(ContinuityConversation.contact_id == contact_id))).scalars().all()
        assert len(convs) == 1
        await db.delete(await db.get(Organization, org_id))
        await db.commit()
