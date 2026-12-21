import datetime
import uuid
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.dependencies import get_current_member, get_db
from app.core.security import create_jwt_token
from app.models.database.foundation import Member, Organization, AuditLog

router = APIRouter(prefix="/platform", tags=["Platform Superadmin"])

class ImpersonateRequest(BaseModel):
    target_org_slug: str
    target_member_email: str | None = None

@router.get("/organizations")
async def list_all_organizations(
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Platform admin view listing all registered organizations."""
    if current_member.role != "platform_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Platform admin privileges required")

    result = await db.execute(select(Organization).order_by(Organization.created_at.desc()))
    return result.scalars().all()

@router.post("/impersonate")
async def impersonate_tenant(
    req: ImpersonateRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Issues a short-lived (15 min) audited impersonation token carrying `impersonated_by` claim."""
    if current_member.role != "platform_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Platform admin privileges required")

    target_org = (await db.execute(
        select(Organization).where(Organization.slug == req.target_org_slug.lower())
    )).scalar_one_or_none()

    if not target_org:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target organization not found")

    # Set tenant context to target org for writing its audit log
    await db.execute(text("SELECT set_config('app.current_org', :o, true)"), {"o": str(target_org.id)})

    # 1. Write an audited record in audit_logs
    audit_entry = AuditLog(
        org_id=target_org.id,
        actor_id=current_member.id,
        action="platform.impersonation.started",
        entity_type="organization",
        entity_id=str(target_org.public_id),
        impersonated_by_id=current_member.id,
        meta={
            "admin_email": current_member.email,
            "target_org": target_org.slug
        }
    )
    db.add(audit_entry)
    await db.flush()

    # 2. Issue short-lived token (15 mins) with impersonated_by claim
    impersonation_token = create_jwt_token(
        {
            "sub": str(current_member.id),
            "org_id": target_org.id,
            "org_public_id": str(target_org.public_id),
            "role": "org_admin",
            "impersonated_by": current_member.email
        },
        expires_delta=datetime.timedelta(minutes=15)
    )

    return {
        "status": "impersonation_granted",
        "target_org": target_org.slug,
        "expires_in_minutes": 15,
        "impersonation_token": impersonation_token
    }
