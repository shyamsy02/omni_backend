import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.dependencies import get_current_member, get_db
from app.models.database.foundation import Member
from app.models.database.ticketing import Ticket, Message, TicketStatus, TicketPriority
from app.schemas.ticket import (
    TicketCreateRequest,
    TicketResponse,
    TicketDetailResponse,
    MessageCreateRequest,
    MessageResponse,
    TicketUpdateRequest
)
from app.services.counter import next_ticket_number

router = APIRouter(prefix="/tickets", tags=["Ticketing"])

@router.get("", response_model=list[TicketResponse])
async def list_tickets(
    status: TicketStatus | None = None,
    priority: TicketPriority | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Lists tickets belonging to the authenticated member's organization.
    Protected by PostgreSQL Row-Level Security.
    """
    stmt = select(Ticket).where(Ticket.org_id == current_member.org_id)
    if status:
        stmt = stmt.where(Ticket.status == status)
    if priority:
        stmt = stmt.where(Ticket.priority == priority)

    stmt = stmt.order_by(Ticket.created_at.desc()).limit(limit).offset(offset)
    result = await db.execute(stmt)
    return result.scalars().all()

@router.post("", response_model=TicketResponse, status_code=status.HTTP_201_CREATED)
async def create_ticket(
    req: TicketCreateRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Creates a new ticket with an atomic, gapless ticket number."""
    # 1. Fetch race-free atomic ticket number
    ticket_num = await next_ticket_number(db, current_member.org_id)

    # 2. Insert ticket
    ticket = Ticket(
        org_id=current_member.org_id,
        ticket_number=ticket_num,
        subject=req.subject,
        status=TicketStatus.open,
        priority=req.priority,
        customer_email=str(req.customer_email) if req.customer_email else None,
        customer_name=req.customer_name,
        metadata_json=req.metadata_json
    )
    db.add(ticket)
    await db.flush()

    # 3. Insert initial message if provided
    if req.initial_message:
        msg = Message(
            org_id=current_member.org_id,
            ticket_id=ticket.id,
            sender_type="agent",
            sender_id=current_member.id,
            body=req.initial_message,
            is_internal=False
        )
        db.add(msg)

    return ticket

@router.get("/{public_id}", response_model=TicketDetailResponse)
async def get_ticket(
    public_id: uuid.UUID,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Retrieves full ticket details and message thread."""
    stmt = select(Ticket).where(
        Ticket.public_id == public_id,
        Ticket.org_id == current_member.org_id
    )
    result = await db.execute(stmt)
    ticket = result.scalar_one_or_none()

    if not ticket:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found"
        )

    # Fetch messages thread
    msg_stmt = (
        select(Message)
        .where(Message.ticket_id == ticket.id, Message.org_id == current_member.org_id)
        .order_by(Message.created_at.asc())
    )
    msg_res = await db.execute(msg_stmt)
    messages = msg_res.scalars().all()

    # Convert to response
    data = TicketDetailResponse.model_validate(ticket)
    data.messages = [MessageResponse.model_validate(m) for m in messages]
    return data

@router.post("/{public_id}/messages", response_model=MessageResponse, status_code=status.HTTP_201_CREATED)
async def post_message(
    public_id: uuid.UUID,
    req: MessageCreateRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Appends an agent reply or internal note to the ticket conversation."""
    stmt = select(Ticket).where(
        Ticket.public_id == public_id,
        Ticket.org_id == current_member.org_id
    )
    result = await db.execute(stmt)
    ticket = result.scalar_one_or_none()

    if not ticket:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found"
        )

    # Update ticket status if closed and agent replies
    if ticket.status == TicketStatus.closed and not req.is_internal:
        ticket.status = TicketStatus.open

    message = Message(
        org_id=current_member.org_id,
        ticket_id=ticket.id,
        sender_type="agent",
        sender_id=current_member.id,
        body=req.body,
        is_internal=req.is_internal,
        metadata_json=req.metadata_json
    )
    db.add(message)
    await db.flush()

    return message

@router.patch("/{public_id}", response_model=TicketResponse)
async def update_ticket(
    public_id: uuid.UUID,
    req: TicketUpdateRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Updates ticket status, priority, or assignee."""
    stmt = select(Ticket).where(
        Ticket.public_id == public_id,
        Ticket.org_id == current_member.org_id
    )
    result = await db.execute(stmt)
    ticket = result.scalar_one_or_none()

    if not ticket:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found"
        )

    if req.status is not None:
        ticket.status = req.status
    if req.priority is not None:
        ticket.priority = req.priority
    if req.assigned_to_id is not None:
        ticket.assigned_to_id = req.assigned_to_id

    await db.flush()
    return ticket
