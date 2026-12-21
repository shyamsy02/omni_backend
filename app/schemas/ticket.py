import datetime
import uuid
from pydantic import BaseModel, ConfigDict, EmailStr
from app.models.database.ticketing import TicketStatus, TicketPriority

class TicketCreateRequest(BaseModel):
    subject: str
    priority: TicketPriority = TicketPriority.normal
    customer_email: EmailStr | None = None
    customer_name: str | None = None
    initial_message: str | None = None
    metadata_json: dict = {}

class MessageCreateRequest(BaseModel):
    body: str
    is_internal: bool = False
    metadata_json: dict = {}

class TicketUpdateRequest(BaseModel):
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    assigned_to_id: int | None = None

class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    sender_type: str
    sender_id: int | None = None
    body: str
    is_internal: bool
    created_at: datetime.datetime

class TicketResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    ticket_number: int
    subject: str
    status: TicketStatus
    priority: TicketPriority
    customer_email: str | None = None
    customer_name: str | None = None
    assigned_to_id: int | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime

class TicketDetailResponse(TicketResponse):
    messages: list[MessageResponse] = []
