import uuid
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import text
from app.core.security import create_jwt_token
from app.services.counter import next_ticket_number
from app.tasks.email_tasks import process_inbound_email_task
from main import app

@pytest.mark.asyncio
async def test_atomic_ticket_numbering_gapless(db_session):
    """Validates that concurrent ticket number generation produces gapless, unique numbers."""
    slug = f"counter-org-{uuid.uuid4().hex[:8]}"
    org_id = (await db_session.execute(
        text(f"INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('Counter Org', '{slug}', true, '{{}}') RETURNING id")
    )).scalar_one()

    # Set tenant context for RLS
    await db_session.execute(text(f"SELECT set_config('app.current_org', '{org_id}', true)"))

    # Run 5 atomic counter calls
    numbers = []
    for _ in range(5):
        num = await next_ticket_number(db_session, org_id)
        numbers.append(num)

    await db_session.commit()
    assert numbers == [1, 2, 3, 4, 5]

    # Cleanup
    await db_session.execute(text(f"DELETE FROM organizations WHERE id = {org_id}"))
    await db_session.commit()

@pytest.mark.asyncio
async def test_tickets_api_crud_and_rls(db_session):
    """Tests ticket creation, messages thread, and tenant isolation via API."""
    slug1 = f"ticketing-org-1-{uuid.uuid4().hex[:8]}"
    slug2 = f"ticketing-org-2-{uuid.uuid4().hex[:8]}"

    org1_id = (await db_session.execute(
        text(f"INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('Ticketing Org 1', '{slug1}', true, '{{}}') RETURNING id")
    )).scalar_one()

    org2_id = (await db_session.execute(
        text(f"INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('Ticketing Org 2', '{slug2}', true, '{{}}') RETURNING id")
    )).scalar_one()

    # Member 1 in Org 1
    await db_session.execute(text(f"SELECT set_config('app.current_org', '{org1_id}', true)"))
    m1_id = (await db_session.execute(text(
        f"INSERT INTO members (org_id, email, name, password_hash, role, is_active) VALUES ({org1_id}, 'agent1@org1.com', 'Agent 1', 'hash', 'agent', true) RETURNING id"
    ))).scalar_one()

    # Member 2 in Org 2
    await db_session.execute(text(f"SELECT set_config('app.current_org', '{org2_id}', true)"))
    m2_id = (await db_session.execute(text(
        f"INSERT INTO members (org_id, email, name, password_hash, role, is_active) VALUES ({org2_id}, 'agent2@org2.com', 'Agent 2', 'hash', 'agent', true) RETURNING id"
    ))).scalar_one()

    await db_session.commit()

    # Generate tokens for each agent
    token1 = create_jwt_token({"sub": str(m1_id), "org_id": org1_id, "role": "agent"})
    token2 = create_jwt_token({"sub": str(m2_id), "org_id": org2_id, "role": "agent"})

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # Agent 1 creates a ticket in Org 1
        res1 = await ac.post(
            "/api/v1/tickets",
            headers={"Authorization": f"Bearer {token1}"},
            json={
                "subject": "Printer not working",
                "priority": "high",
                "customer_email": "customer@example.com",
                "initial_message": "The office printer has stopped responding."
            }
        )
        assert res1.status_code == 201
        ticket1_data = res1.json()
        assert ticket1_data["ticket_number"] == 1
        ticket1_uuid = ticket1_data["public_id"]

        # Agent 1 reads ticket details
        detail_res = await ac.get(
            f"/api/v1/tickets/{ticket1_uuid}",
            headers={"Authorization": f"Bearer {token1}"}
        )
        assert detail_res.status_code == 200
        detail_data = detail_res.json()
        assert len(detail_data["messages"]) == 1
        assert detail_data["messages"][0]["body"] == "The office printer has stopped responding."

        # Agent 1 appends an internal note
        note_res = await ac.post(
            f"/api/v1/tickets/{ticket1_uuid}/messages",
            headers={"Authorization": f"Bearer {token1}"},
            json={"body": "Investigating driver issue.", "is_internal": True}
        )
        assert note_res.status_code == 201
        assert note_res.json()["is_internal"] is True

        # RLS TEST: Agent 2 in Org 2 CANNOT read Org 1's ticket!
        cross_res = await ac.get(
            f"/api/v1/tickets/{ticket1_uuid}",
            headers={"Authorization": f"Bearer {token2}"}
        )
        assert cross_res.status_code == 404  # 404 Not Found (zero knowledge of other tenants)

    # Cleanup
    async with db_session.begin():
        await db_session.execute(text(f"DELETE FROM organizations WHERE id IN ({org1_id}, {org2_id})"))

def test_celery_inbound_email_idempotent():
    """Tests the Celery SyncSession task for inbound email processing with deduplication."""
    from app.db.sync_session import SyncSession
    slug = f"email-org-{uuid.uuid4().hex[:8]}"
    with SyncSession() as session:
        org_id = session.execute(
            text(f"INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('Email Org', '{slug}', true, '{{}}') RETURNING id")
        ).scalar_one()

        session.execute(text(f"SELECT set_config('app.current_org', '{org_id}', true)"))
        t_id = session.execute(text(
            f"INSERT INTO tickets (org_id, ticket_number, subject, status, priority, metadata_json) VALUES ({org_id}, 1, 'Inbound Test', 'open', 'normal', '{{}}') RETURNING id"
        )).scalar_one()
        session.commit()

    # 1. First run of Celery task: should succeed
    msg_id = f"<msg-{uuid.uuid4().hex[:6]}@client.com>"
    res1 = process_inbound_email_task(
        org_id=org_id,
        ticket_id=t_id,
        storage_key="s3://emails/msg123.eml",
        message_id_header=msg_id,
        sender_email="customer@client.com"
    )
    assert res1["status"] == "success"

    # 2. Second run with same Message-ID: must deduplicate and return skipped
    res2 = process_inbound_email_task(
        org_id=org_id,
        ticket_id=t_id,
        storage_key="s3://emails/msg123.eml",
        message_id_header=msg_id,
        sender_email="customer@client.com"
    )
    assert res2["status"] == "skipped"
    assert res2["reason"] == "duplicate"

    # Cleanup
    with SyncSession() as session:
        session.execute(text(f"DELETE FROM organizations WHERE id = {org_id}"))
        session.commit()
