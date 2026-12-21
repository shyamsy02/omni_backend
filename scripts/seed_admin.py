import asyncio
import os
import sys

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text
from app.db.session import AsyncSessionLocal
from app.core.security import hash_password

async def seed():
    async with AsyncSessionLocal() as session:
        # Check if org exists
        res = await session.execute(text("SELECT id FROM organizations WHERE slug = 'taskvocal'"))
        org_id = res.scalar_one_or_none()
        if not org_id:
            res = await session.execute(text("INSERT INTO organizations (name, slug, is_active, metadata_json) VALUES ('TaskVocal', 'taskvocal', true, '{}') RETURNING id"))
            org_id = res.scalar_one()
            print(f"Created Organization TaskVocal with id: {org_id}")

        # Set tenant context for RLS
        await session.execute(text(f"SELECT set_config('app.current_org', '{org_id}', true)"))

        # OrgCounter
        counter = await session.execute(text(f"SELECT org_id FROM org_counters WHERE org_id = {org_id}"))
        if not counter.scalar_one_or_none():
            await session.execute(text(f"INSERT INTO org_counters (org_id, next_ticket_number) VALUES ({org_id}, 1)"))

        # Password hash
        pwd_hash = hash_password("TaskOmni!2026")

        # 1. Admin account: admin@taskvocal.com
        m_admin = await session.execute(text("SELECT id FROM members WHERE email = 'admin@taskvocal.com'"))
        m_admin_id = m_admin.scalar_one_or_none()
        if not m_admin_id:
            await session.execute(text(f"INSERT INTO members (org_id, email, name, password_hash, role, is_active) VALUES ({org_id}, 'admin@taskvocal.com', 'Admin User', '{pwd_hash}', 'platform_admin', true)"))
            print("Created platform_admin: admin@taskvocal.com")
        else:
            await session.execute(text(f"UPDATE members SET password_hash = '{pwd_hash}' WHERE id = {m_admin_id}"))
            print("Updated password for admin@taskvocal.com")

        # 2. Owner account: owner@taskvocal.com
        m_owner = await session.execute(text("SELECT id FROM members WHERE email = 'owner@taskvocal.com'"))
        m_owner_id = m_owner.scalar_one_or_none()
        if not m_owner_id:
            await session.execute(text(f"INSERT INTO members (org_id, email, name, password_hash, role, is_active) VALUES ({org_id}, 'owner@taskvocal.com', 'Owner User', '{pwd_hash}', 'platform_admin', true)"))
            print("Created platform_admin: owner@taskvocal.com")
        else:
            await session.execute(text(f"UPDATE members SET password_hash = '{pwd_hash}' WHERE id = {m_owner_id}"))
            print("Updated password for owner@taskvocal.com")

        # 3. Agent account: agent@taskvocal.com
        m_agent = await session.execute(text("SELECT id FROM members WHERE email = 'agent@taskvocal.com'"))
        m_agent_id = m_agent.scalar_one_or_none()
        if not m_agent_id:
            await session.execute(text(f"INSERT INTO members (org_id, email, name, password_hash, role, is_active) VALUES ({org_id}, 'agent@taskvocal.com', 'Agent User', '{pwd_hash}', 'agent', true)"))
            print("Created agent: agent@taskvocal.com")

        await session.commit()
        print("Database seed completed successfully!")

if __name__ == "__main__":
    asyncio.run(seed())
