import datetime
import pytest
from fastapi import HTTPException
from sqlalchemy import select, text

from app.api.v1.routes.continuity import (
    MergeContactsRequest,
    delete_contact_on_request,
    merge_contacts,
)
from app.db.session import AsyncSessionLocal
from app.models.database.bots import Bot
from app.models.database.continuity import (
    ContactIdentity,
    ContinuityContact,
    ContinuityConversation,
    ContinuityMessage,
)
from app.models.database.foundation import AuditLog, Member, Organization
from app.services.channel_adapters import get_channel_adapter
from app.services.continuity import resolve_conversation


def test_channel_adapters_web_and_whatsapp_24h_window():
    web = get_channel_adapter("web")
    inbound = web.parse_inbound({"visitor_id": "v_abc123", "message": "Where is my order?"})
    assert inbound.channel == "web"
    assert inbound.external_id == "v_abc123"
    assert inbound.body == "Where is my order?"

    out_web = web.format_outbound("Your order is on the way.")
    assert out_web.message_type == "text"
    assert out_web.stub is False

    wa = get_channel_adapter("whatsapp")
    wa_in = wa.parse_inbound({"from": "+919876543210", "body": "Hi", "message_id": "wamid.1"})
    assert wa_in.channel == "whatsapp"
    assert wa_in.phone == "+919876543210"

    now = datetime.datetime.now(datetime.timezone.utc)
    # Inside 24h window -> free-form text allowed
    out_inside = wa.format_outbound("Hello!", last_inbound_at=now - datetime.timedelta(hours=2))
    assert out_inside.message_type == "text"
    assert out_inside.stub is True

    # Outside 24h window -> requires template
    with pytest.raises(ValueError, match="template_name"):
        wa.format_outbound("Follow-up", last_inbound_at=now - datetime.timedelta(hours=25))

    out_template = wa.format_outbound(
        "Order update",
        last_inbound_at=now - datetime.timedelta(hours=25),
        template_name="order_status_v1",
    )
    assert out_template.message_type == "template"
    assert out_template.template_name == "order_status_v1"

    tg = get_channel_adapter("telegram")
    assert tg.parse_inbound({"chat_id": "999", "text": "ping"}).channel == "telegram"
    em = get_channel_adapter("email")
    assert em.parse_inbound({"from_email": "a@b.com", "body": "help"}).channel == "email"


@pytest.mark.asyncio
async def test_merge_contacts_delete_and_cross_tenant_isolation():
    async with AsyncSessionLocal() as db:
        ts = datetime.datetime.now().timestamp()
        org_a = Organization(name="MergeOrgA", slug=f"merge-a-{ts}")
        org_b = Organization(name="MergeOrgB", slug=f"merge-b-{ts}")
        db.add_all([org_a, org_b])
        await db.flush()

        await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_a.id)})
        admin_a = Member(org_id=org_a.id, name="Admin A", email=f"admin-a-{ts}@example.com", password_hash="test_hash", role="admin")
        db.add(admin_a)
        await db.flush()

        await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_b.id)})
        admin_b = Member(org_id=org_b.id, name="Admin B", email=f"admin-b-{ts}@example.com", password_hash="test_hash", role="admin")
        db.add(admin_b)
        await db.flush()

        await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(org_a.id)})
        bot_a = Bot(org_id=org_a.id, name="BotA", memory_enabled=True, resume_window_days=7)
        db.add(bot_a)
        await db.flush()

        t1 = await resolve_conversation(
            db, org_id=org_a.id, bot_id=bot_a.id, channel="web", external_id="v_merge_1", message_body="First msg"
        )
        t2 = await resolve_conversation(
            db, org_id=org_a.id, bot_id=bot_a.id, channel="telegram", external_id="tg_merge_2", message_body="Second msg"
        )
        c1, c2 = t1.conversation, t2.conversation
        src_contact_id, dst_contact_id = c1.contact_id, c2.contact_id
        assert src_contact_id != dst_contact_id

        res = await merge_contacts(
            MergeContactsRequest(sourceContactId=src_contact_id, targetContactId=dst_contact_id),
            current_member=admin_a,
            db=db,
        )
        assert res["ok"] is True
        assert res["movedConversations"] == 1
        assert res["movedIdentities"] == 1

        # Both conversations and their messages now belong to target contact
        target_convs = (
            await db.execute(
                select(ContinuityConversation).where(ContinuityConversation.contact_id == dst_contact_id)
            )
        ).scalars().all()
        assert len(target_convs) == 2

        msgs = (
            await db.execute(
                select(ContinuityMessage).where(ContinuityMessage.conversation_id.in_([c1.id, c2.id]))
            )
        ).scalars().all()
        assert len(msgs) == 2

        # Source contact is soft-deleted
        src = (
            await db.execute(select(ContinuityContact).where(ContinuityContact.id == src_contact_id))
        ).scalar_one()
        assert src.deleted_at is not None

        # AuditLog recorded
        merge_audit = (
            await db.execute(
                select(AuditLog).where(
                    AuditLog.org_id == org_a.id,
                    AuditLog.action == "continuity.contact.merge",
                )
            )
        ).scalar_one()
        assert merge_audit.entity_id == str(dst_contact_id)

        # Cross-tenant isolation: admin_b cannot merge or delete org_a's contact
        with pytest.raises(HTTPException) as exc:
            await delete_contact_on_request(dst_contact_id, current_member=admin_b, db=db)
        assert exc.value.status_code == 404

        # Switch back to org_a and delete-on-request
        del_res = await delete_contact_on_request(dst_contact_id, current_member=admin_a, db=db)
        assert del_res["ok"] is True
        deleted = (
            await db.execute(select(ContinuityContact).where(ContinuityContact.id == dst_contact_id))
        ).scalar_one()
        assert deleted.deleted_at is not None
        assert deleted.phone_e164 is None

        del_audit = (
            await db.execute(
                select(AuditLog).where(
                    AuditLog.org_id == org_a.id,
                    AuditLog.action == "continuity.contact.delete",
                )
            )
        ).scalar_one()
        assert del_audit.entity_id == str(dst_contact_id)

        await db.rollback()
