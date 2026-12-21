import datetime
import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.db.session import AsyncSessionLocal
from app.models.database.bots import Bot
from app.models.database.continuity import ContactIdentity, ContinuityContact
from app.models.database.foundation import Organization
from app.services.continuity import build_llm_context, resolve_conversation
from app.services.identity import (
    can_access_personal_data,
    filter_context_for_identity,
    mask_phone,
    normalize_phone_e164,
    request_otp,
    verify_otp_and_link,
)


def test_phone_normalization_and_masking():
    variants = ["9876543210", "+91 98765-43210", "00919876543210", "(91) 98765 43210"]
    assert all(normalize_phone_e164(v) == "+919876543210" for v in variants)
    assert mask_phone("+919876543210") == "+91 98XXX XXX10"


@pytest.mark.asyncio
async def test_unverified_gating_and_otp_linking_and_security():
    async with AsyncSessionLocal() as db:
        org = Organization(name="OtpOrg", slug=f"otp-{datetime.datetime.now().timestamp()}")
        db.add(org)
        await db.flush()
        await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org.id)})

        bot = Bot(org_id=org.id, name="OTP Bot", memory_enabled=True, resume_window_days=7)
        db.add(bot)
        await db.flush()

        # Existing verified contact with WhatsApp history
        existing = ContinuityContact(org_id=org.id, name="Priya", phone_e164="+919876543210")
        db.add(existing)
        await db.flush()
        wa_ident = ContactIdentity(
            org_id=org.id,
            contact_id=existing.id,
            channel="whatsapp",
            external_id="+919876543210",
            verified_at=datetime.datetime.now(datetime.timezone.utc),
        )
        db.add(wa_ident)
        await db.flush()

        await resolve_conversation(
            db,
            org_id=org.id,
            bot_id=bot.id,
            channel="whatsapp",
            external_id="+919876543210",
            message_body="Private order #999",
        )

        # New unverified web visitor: must NOT see private history
        web_turn = await resolve_conversation(
            db, org_id=org.id, bot_id=bot.id, channel="web", external_id="v_unverified", message_body="hi"
        )
        assert can_access_personal_data(web_turn.identity) is False
        raw_ctx = await build_llm_context(
            db, org_id=org.id, conversation_id=web_turn.conversation.id, bot_id=bot.id
        )
        safe_ctx = filter_context_for_identity(raw_ctx, web_turn.identity)
        assert safe_ctx["verified"] is False
        assert safe_ctx["messages"] == []
        assert safe_ctx["summary"] is None

        # Request OTP and test wrong attempts + expiry + replay
        challenge, code = await request_otp(db, org_id=org.id, raw_phone="9876543210", contact_id=web_turn.contact.id)
        for _ in range(5):
            with pytest.raises(HTTPException) as bad:
                await verify_otp_and_link(
                    db,
                    org_id=org.id,
                    channel="web",
                    external_id="v_unverified",
                    raw_phone="9876543210",
                    otp_code="000000",
                )
            assert bad.value.status_code == 400

        # 6th attempt locked out (429)
        with pytest.raises(HTTPException) as locked:
            await verify_otp_and_link(
                db,
                org_id=org.id,
                channel="web",
                external_id="v_unverified",
                raw_phone="9876543210",
                otp_code=code,
            )
        assert locked.value.status_code == 429

        # Fresh OTP -> verify succeeds and links web identity to Priya!
        _, code2 = await request_otp(db, org_id=org.id, raw_phone="+91 98765-43210")
        linked_contact, linked_ident = await verify_otp_and_link(
            db,
            org_id=org.id,
            channel="web",
            external_id="v_unverified",
            raw_phone="+91 98765 43210",
            otp_code=code2,
        )
        assert linked_contact.id == existing.id
        assert can_access_personal_data(linked_ident) is True

        # Replay of same OTP must fail
        with pytest.raises(HTTPException):
            await verify_otp_and_link(
                db,
                org_id=org.id,
                channel="web",
                external_id="v_unverified",
                raw_phone="+919876543210",
                otp_code=code2,
            )

        await db.rollback()
