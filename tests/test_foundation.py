import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import text
from app.core.security import hash_password, verify_password, create_jwt_token, decode_jwt_token
from app.db.session import AsyncSessionLocal
from main import app

@pytest.mark.asyncio
async def test_argon2_password_hashing():
    raw_pass = "SecureSupportPass99!"
    hashed = hash_password(raw_pass)
    assert hashed != raw_pass
    assert verify_password(raw_pass, hashed) is True
    assert verify_password("WrongPassword123", hashed) is False

@pytest.mark.asyncio
async def test_jwt_token_claims():
    payload = {"sub": "123", "org_id": 42, "role": "org_admin"}
    token = create_jwt_token(payload)
    decoded = decode_jwt_token(token)
    assert decoded["sub"] == "123"
    assert decoded["org_id"] == 42
    assert decoded["role"] == "org_admin"
    assert "exp" in decoded

@pytest.mark.asyncio
async def test_health_endpoints():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.get("/api/v1/health")
        assert res.status_code == 200
        assert res.json()["status"] == "ok"

@pytest.mark.asyncio
async def test_database_row_level_security_enforcement():
    """Validates that PostgreSQL RLS blocks cross-tenant reads."""
    async with AsyncSessionLocal() as session:
        # Create two test organizations
        org_a = (await session.execute(
            text("INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('Tenant A', 'tenant-a-test', true, '{}') RETURNING id")
        )).scalar_one()

        org_b = (await session.execute(
            text("INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('Tenant B', 'tenant-b-test', true, '{}') RETURNING id")
        )).scalar_one()

        # Insert member into Org A with tenant context A
        await session.execute(text(f"SELECT set_config('app.current_org', '{org_a}', true)"))
        await session.execute(text(
            f"INSERT INTO members (org_id, email, name, password_hash, role, is_active) VALUES ({org_a}, 'a@test.com', 'Agent A', 'hash', 'agent', true)"
        ))

        # Insert member into Org B with tenant context B
        await session.execute(text(f"SELECT set_config('app.current_org', '{org_b}', true)"))
        await session.execute(text(
            f"INSERT INTO members (org_id, email, name, password_hash, role, is_active) VALUES ({org_b}, 'b@test.com', 'Agent B', 'hash', 'agent', true)"
        ))

        # 1. Test when session is set to Tenant A:
        await session.execute(text(f"SELECT set_config('app.current_org', '{org_a}', true)"))
        members_a = (await session.execute(text("SELECT email FROM members"))).scalars().all()
        assert "a@test.com" in members_a
        assert "b@test.com" not in members_a  # RLS MUST HIDE TENANT B

        # 2. Test when session is set to Tenant B:
        await session.execute(text(f"SELECT set_config('app.current_org', '{org_b}', true)"))
        members_b = (await session.execute(text("SELECT email FROM members"))).scalars().all()
        assert "b@test.com" in members_b
        assert "a@test.com" not in members_b  # RLS MUST HIDE TENANT A

        # 3. Test default deny when app.current_org is unset / empty:
        await session.execute(text("SELECT set_config('app.current_org', '', true)"))
        members_none = (await session.execute(text("SELECT email FROM members"))).scalars().all()
        assert len(members_none) == 0  # Unset tenant context returns 0 rows!

        # Cleanup test data
        await session.execute(text(f"DELETE FROM organizations WHERE id IN ({org_a}, {org_b})"))
        await session.commit()
