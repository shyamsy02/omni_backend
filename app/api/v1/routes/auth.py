from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
import uuid
from app.api.v1.dependencies import get_db, get_current_member, set_tenant_context
from app.core.security import hash_password, verify_password, create_jwt_token
from app.models.database.foundation import Organization, Member, OrgCounter, AuditLog

router = APIRouter(prefix="/auth", tags=["Authentication"])

class SignUpRequest(BaseModel):
    org_name: str
    org_slug: str
    admin_name: str
    admin_email: EmailStr
    password: str

class SignInRequest(BaseModel):
    email: EmailStr
    password: str
    org_slug: str | None = None

class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    member: dict
    organization: dict

@router.post("/sign-up", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def sign_up(
    req: SignUpRequest,
    db: AsyncSession = Depends(get_db)
):
    """Registers a new Organization, its primary Admin Member, and initializes counter."""
    slug_check = await db.execute(
        select(Organization).where(Organization.slug == req.org_slug.lower())
    )
    if slug_check.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Organization slug is already taken"
        )

    # Create the new organization
    org = Organization(
        name=req.org_name,
        slug=req.org_slug.lower(),
        is_active=True
    )
    db.add(org)
    await db.flush()

    # Bind the tenant RLS context before writing tenant-scoped rows
    await set_tenant_context(db, org.id)

    # Initialize the per-organization ticket counter
    counter = OrgCounter(org_id=org.id, next_ticket_number=1)
    db.add(counter)

    # Create the primary admin member
    member = Member(
        org_id=org.id,
        email=req.admin_email.lower(),
        name=req.admin_name,
        password_hash=hash_password(req.password),
        role="org_admin",
        is_active=True
    )
    db.add(member)
    await db.flush()

    # Record audit trail entry
    audit = AuditLog(
        org_id=org.id,
        actor_id=member.id,
        action="organization.created",
        entity_type="organization",
        entity_id=str(org.public_id),
        meta={"admin_email": member.email}
    )
    db.add(audit)

    # Issue JWT access token
    token = create_jwt_token({
        "sub": str(member.id),
        "public_id": str(member.public_id),
        "org_id": org.id,
        "org_public_id": str(org.public_id),
        "role": member.role
    })

    return {
        "access_token": token,
        "token_type": "bearer",
        "member": {
            "public_id": str(member.public_id),
            "email": member.email,
            "name": member.name,
            "role": member.role
        },
        "organization": {
            "public_id": str(org.public_id),
            "name": org.name,
            "slug": org.slug
        }
    }

@router.post("/sign-in", response_model=AuthResponse)
async def sign_in(
    req: SignInRequest,
    db: AsyncSession = Depends(get_db)
):
    """Authenticates member with Argon2id and returns JWT."""
    # Allow tenant lookup across organizations for authentication
    await db.execute(text("SELECT set_config('app.is_internal_auth', 'true', true)"))

    stmt = select(Member).where(
        Member.email == req.email.lower(),
        Member.is_active == True
    )
    if req.org_slug:
        stmt = stmt.join(Organization).where(Organization.slug == req.org_slug.lower())

    result = await db.execute(stmt)
    members = result.scalars().all()

    matched_member = None
    for m in members:
        if verify_password(req.password, m.password_hash):
            matched_member = m
            break

    if not matched_member:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials"
        )

    # Ensure the owning organization is active
    org = await db.get(Organization, matched_member.org_id)
    if not org or not org.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization is suspended or inactive"
        )

    # Issue JWT access token
    token = create_jwt_token({
        "sub": str(matched_member.id),
        "public_id": str(matched_member.public_id),
        "org_id": org.id,
        "org_public_id": str(org.public_id),
        "role": matched_member.role
    })

    return {
        "access_token": token,
        "token_type": "bearer",
        "member": {
            "public_id": str(matched_member.public_id),
            "email": matched_member.email,
            "name": matched_member.name,
            "role": matched_member.role
        },
        "organization": {
            "public_id": str(org.public_id),
            "name": org.name,
            "slug": org.slug
        }
    }

@router.get("/me")
async def get_me(
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Returns currently authenticated member profile with public UUID."""
    org = await db.get(Organization, current_member.org_id)

    return {
        "public_id": str(current_member.public_id),
        "email": current_member.email,
        "name": current_member.name,
        "role": current_member.role,
        "organization": {
            "public_id": str(org.public_id) if org else None,
            "name": org.name if org else None,
            "slug": org.slug if org else None
        }
    }
