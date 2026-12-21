import uuid
import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import text
from app.core.security import create_jwt_token, hash_api_key
from app.services.llm.deepseek import DeepSeekProvider, redact_pii
from app.services.embeddings import compute_content_hash, generate_local_embedding, cosine_similarity
from main import app

@pytest.mark.asyncio
async def test_pii_redaction_and_ai_triage():
    """Validates that PII (emails, phones, cards) is redacted before LLM processing."""
    raw_text = "Urgent: Payment failed for john.doe@company.com with card 4111-2222-3333-4444, call +1-555-123-4567"
    redacted = redact_pii(raw_text)
    assert "john.doe@company.com" not in redacted
    assert "[REDACTED_EMAIL]" in redacted
    assert "4111-2222-3333-4444" not in redacted
    assert "[REDACTED_CARD]" in redacted
    assert "+1-555-123-4567" not in redacted
    assert "[REDACTED_PHONE]" in redacted

    provider = DeepSeekProvider()
    result = await provider.triage("Payment Issue", raw_text)
    assert result["suggested_priority"] == "urgent"
    assert result["category"] == "billing"
    assert result["detected_sentiment"] == "negative"

@pytest.mark.asyncio
async def test_local_embeddings_cosine_similarity():
    """Tests deterministic unit vector generation and cosine similarity."""
    t1 = "How to configure SMTP email delivery"
    t2 = "How to configure email SMTP setup"
    t3 = "Refund policy for damaged goods"

    v1 = generate_local_embedding(t1)
    v2 = generate_local_embedding(t2)
    v3 = generate_local_embedding(t3)

    assert len(v1) == 384
    sim_close = cosine_similarity(v1, v2)
    sim_far = cosine_similarity(v1, v3)
    assert sim_close > sim_far

@pytest.mark.asyncio
async def test_api_key_generation_and_hashing(db_session):
    """Tests creating an API key, showing the raw key once, and storing the HMAC hash."""
    slug = f"api-org-{uuid.uuid4().hex[:8]}"
    org_id = (await db_session.execute(
        text(f"INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('API Org', '{slug}', true, '{{}}') RETURNING id")
    )).scalar_one()

    await db_session.execute(text(f"SELECT set_config('app.current_org', '{org_id}', true)"))
    m_id = (await db_session.execute(text(
        f"INSERT INTO members (org_id, email, name, password_hash, role, is_active) VALUES ({org_id}, 'admin@apiorg.com', 'Admin', 'hash', 'org_admin', true) RETURNING id"
    ))).scalar_one()
    await db_session.commit()

    token = create_jwt_token({"sub": str(m_id), "org_id": org_id, "role": "org_admin"})

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.post(
            "/api/v1/integrations/api-keys",
            headers={"Authorization": f"Bearer {token}"},
            json={"name": "Zapier CRM Sync", "scopes": ["read:tickets"]}
        )
        assert res.status_code == 201
        data = res.json()
        assert data["key_prefix"].startswith("tvk_")
        assert "api_key" in data
        raw_key = data["api_key"]
        expected_hash = hash_api_key(raw_key)

        # Set tenant context to query RLS-protected api_keys table
        await db_session.execute(text(f"SELECT set_config('app.current_org', '{org_id}', true)"))

        # Verify database stored hash, NOT raw key
        stored_hash = (await db_session.execute(
            text(f"SELECT key_hash FROM api_keys WHERE key_prefix = '{data['key_prefix']}'")
        )).scalar_one()
        assert stored_hash == expected_hash

    # Cleanup
    await db_session.execute(text(f"DELETE FROM organizations WHERE id = {org_id}"))
    await db_session.commit()

@pytest.mark.asyncio
async def test_superadmin_audited_impersonation(db_session):
    """Tests that platform admin impersonation writes an audit log and issues a token with impersonated_by claim."""
    admin_slug = f"platform-org-{uuid.uuid4().hex[:8]}"
    target_slug = f"target-tenant-{uuid.uuid4().hex[:8]}"

    # Platform Org
    admin_org_id = (await db_session.execute(
        text(f"INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('Platform Org', '{admin_slug}', true, '{{}}') RETURNING id")
    )).scalar_one()

    # Target Tenant Org
    target_org_id = (await db_session.execute(
        text(f"INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('Target Tenant', '{target_slug}', true, '{{}}') RETURNING id")
    )).scalar_one()

    # Platform Admin Member
    await db_session.execute(text(f"SELECT set_config('app.current_org', '{admin_org_id}', true)"))
    admin_m_id = (await db_session.execute(text(
        f"INSERT INTO members (org_id, email, name, password_hash, role, is_active) VALUES ({admin_org_id}, 'super@platform.com', 'Super', 'hash', 'platform_admin', true) RETURNING id"
    ))).scalar_one()
    await db_session.commit()

    token = create_jwt_token({"sub": str(admin_m_id), "org_id": admin_org_id, "role": "platform_admin"})

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.post(
            "/api/v1/platform/impersonate",
            headers={"Authorization": f"Bearer {token}"},
            json={"target_org_slug": target_slug}
        )
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "impersonation_granted"
        assert "impersonation_token" in data

        # Check audit log in target org
        await db_session.execute(text(f"SELECT set_config('app.current_org', '{target_org_id}', true)"))
        audit_action = (await db_session.execute(
            text(f"SELECT action FROM audit_logs WHERE org_id = {target_org_id} AND impersonated_by_id = {admin_m_id}")
        )).scalar_one()
        assert audit_action == "platform.impersonation.started"

    # Cleanup
    await db_session.execute(text(f"DELETE FROM organizations WHERE id IN ({admin_org_id}, {target_org_id})"))
    await db_session.commit()
