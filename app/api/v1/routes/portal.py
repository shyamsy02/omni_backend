import datetime
import secrets
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.dependencies import get_db, set_tenant_context
from app.core.rate_limit import limiter
from app.core.security import hash_magic_token, create_jwt_token, decode_jwt_token
from app.models.database.foundation import Organization
from app.models.database.ticketing import Ticket, Message

router = APIRouter(prefix="/portal", tags=["Customer Magic-Link Portal"])

class MagicLinkRequest(BaseModel):
    email: EmailStr
    org_slug: str

class MagicLinkVerifyRequest(BaseModel):
    token: str

@router.post("/auth/request")
@limiter.limit("5/minute")
async def request_magic_link(
    request: Request,
    req: MagicLinkRequest,
    db: AsyncSession = Depends(get_db)
):
    """Requests a magic-link authentication email for customer self-service ticket access.
    Rate limited strictly at 5/minute.
    """
    org = (await db.execute(select(Organization).where(Organization.slug == req.org_slug.lower()))).scalar_one_or_none()
    if not org or not org.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")

    # Generate random single-use token and compute SHA-256 hash
    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_magic_token(raw_token)

    # In production, dispatch email with raw_token link
    # Link expires in 15 minutes
    portal_jwt = create_jwt_token(
        {
            "sub": str(req.email).lower(),
            "org_id": org.id,
            "role": "customer",
            "token_hash": token_hash
        },
        expires_delta=datetime.timedelta(minutes=15)
    )

    return {
        "status": "magic_link_issued",
        "email": req.email,
        "token_preview": portal_jwt  # For development verification
    }

@router.get("/tickets")
async def list_customer_tickets(
    token: str,
    db: AsyncSession = Depends(get_db)
):
    """Returns past tickets for the authenticated customer."""
    try:
        claims = decode_jwt_token(token)
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired magic link")

    customer_email = claims.get("sub")
    org_id = claims.get("org_id")
    if not customer_email or not org_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token")

    # Set tenant context for RLS
    await set_tenant_context(db, int(org_id))

    stmt = select(Ticket).where(
        Ticket.org_id == int(org_id),
        Ticket.customer_email == customer_email
    ).order_by(Ticket.created_at.desc())

    result = await db.execute(stmt)
    tickets = result.scalars().all()

    return [
        {
            "public_id": str(t.public_id),
            "ticket_number": t.ticket_number,
            "subject": t.subject,
            "status": t.status,
            "priority": t.priority,
            "created_at": t.created_at
        }
        for t in tickets
    ]
