import datetime
import pytest
from sqlalchemy import select, text
from app.db.session import AsyncSessionLocal
from app.models.database.bots import Bot
from app.models.database.continuity import (
    ContactIdentity,
    ContinuityContact,
    ContinuityConversation,
    ContinuityMessage,
    OtpChallenge,
)


@pytest.mark.asyncio
async def test_phase1_schema_rls_and_backfill():
    async with AsyncSessionLocal() as db:
        assert hasattr(Bot, "memory_enabled")
        assert hasattr(Bot, "resume_window_days")
        assert hasattr(Bot, "require_otp_for_linking")

        res = await db.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'taskomni'
                  AND c.relname IN ('contacts', 'contact_identities', 'conversations', 'messages', 'otp_challenges')
                """
            )
        )
        rows = {r[0]: (r[1], r[2]) for r in res.all()}
        assert len(rows) == 5
        for tbl, (rls, force_rls) in rows.items():
            assert rls is True, f"RLS not enabled on {tbl}"
            assert force_rls is True, f"FORCE RLS not enabled on {tbl}"


@pytest.mark.asyncio
async def test_phase1_rls_tenant_isolation():
    async with AsyncSessionLocal() as db:
        # Org 101 context
        await db.execute(text("SELECT set_config('app.current_org', '101', true)"))
        c1 = ContinuityContact(org_id=101, name="Alice", phone_e164="+919800000001")
        db.add(c1)
        await db.flush()

        id1 = ContactIdentity(org_id=101, contact_id=c1.id, channel="web", external_id="v_org1")
        conv1 = ContinuityConversation(org_id=101, contact_id=c1.id, channel="web", status="open")
        db.add_all([id1, conv1])
        await db.flush()

        msg1 = ContinuityMessage(org_id=101, conversation_id=conv1.id, role="visitor", channel="web", body="hi 101")
        otp1 = OtpChallenge(
            org_id=101,
            contact_id=c1.id,
            phone_e164="+919800000001",
            otp_hash="a" * 64,
            expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=5),
        )
        db.add_all([msg1, otp1])
        await db.flush()

        # Switch to Org 102 context: RLS must hide Org 101 rows completely!
        await db.execute(text("SELECT set_config('app.current_org', '102', true)"))
        hidden_contacts = (await db.execute(select(ContinuityContact))).scalars().all()
        assert all(c.org_id == 102 for c in hidden_contacts)

        c2 = ContinuityContact(org_id=102, name="Bob", phone_e164="+919800000001")
        db.add(c2)
        await db.flush()

        res_102 = (await db.execute(select(ContinuityContact))).scalars().all()
        assert [c.name for c in res_102] == ["Bob"]

        await db.rollback()
