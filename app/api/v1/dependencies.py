from typing import AsyncGenerator
from fastapi import Depends, HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.security import decode_jwt_token
from app.db.session import AsyncSessionLocal
from app.models.database.foundation import Member, Organization

security = HTTPBearer(auto_error=False)

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yields transactional async database session."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise

async def set_tenant_context(session: AsyncSession, org_id: int) -> None:
    """Sets PostgreSQL session config for Row-Level Security (RLS)."""
    await session.execute(
        text("SELECT set_config('app.current_org', :o, true)"),
        {"o": str(org_id)}
    )

async def get_current_member(
    auth: HTTPAuthorizationCredentials | None = Security(security),
    session: AsyncSession = Depends(get_db)
) -> Member:
    """Extracts and verifies member from JWT token and binds tenant RLS."""
    if not auth or not auth.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication credentials"
        )

    try:
        payload = decode_jwt_token(auth.credentials)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token"
        )

    if payload.get("bridge") is True and payload.get("email") and payload.get("org_slug"):
        org_slug = str(payload["org_slug"])
        org_res = await session.execute(select(Organization).where(Organization.slug == org_slug))
        org = org_res.scalar_one_or_none()
        if not org:
            org = Organization(name=str(payload.get("org_name") or org_slug), slug=org_slug)
            session.add(org)
            await session.flush()

        await set_tenant_context(session, org.id)
        email = str(payload["email"]).lower()
        mem_res = await session.execute(
            select(Member).where(Member.org_id == org.id, Member.email == email)
        )
        member = mem_res.scalar_one_or_none()
        if not member:
            member = Member(
                org_id=org.id,
                email=email,
                name=str(payload.get("name") or email.split("@")[0]),
                role=str(payload.get("role") or "owner"),
                password_hash="bridge-session",
                is_active=True,
            )
            session.add(member)
            await session.flush()
        return member

    member_id = payload.get("sub")
    org_id = payload.get("org_id")
    if not member_id or not org_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed token claims"
        )

    # Set PostgreSQL RLS tenant context
    await set_tenant_context(session, int(org_id))

    stmt = select(Member).where(
        Member.id == int(member_id),
        Member.org_id == int(org_id),
        Member.is_active == True
    )
    result = await session.execute(stmt)
    member = result.scalar_one_or_none()

    if not member:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Member not found or inactive"
        )

    return member
