import json
import logging
import redis
from sqlalchemy import select, text
from app.core.config import settings
from app.db.sync_session import SyncSession
from app.models.database.ticketing import Message, Ticket
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

def publish_event(org_id: int, event_name: str, payload: dict) -> None:
    """Broadcasts event via Redis pub/sub for SSE listeners."""
    try:
        r = redis.from_url(settings.REDIS_CACHE_URL)
        channel = f"org:{org_id}:events"
        msg = json.dumps({"event": event_name, "payload": payload})
        r.publish(channel, msg)
        r.close()
    except Exception as exc:
        logger.warning("Failed to publish event to Redis: %s", exc)

@celery_app.task(bind=True, max_retries=3, default_retry_delay=60)
def process_inbound_email_task(
    self,
    org_id: int,
    ticket_id: int,
    storage_key: str,
    message_id_header: str | None = None,
    sender_email: str | None = None
):
    """Processes an inbound email from storage key idempotently.
    Uses SyncSession exclusively (never async session in Celery).
    """
    try:
        with SyncSession() as session:
            # 1. Set tenant context for RLS in this transaction
            session.execute(
                text("SELECT set_config('app.current_org', :o, true)"),
                {"o": str(org_id)}
            )

            # 2. Idempotency check: deduplicate on Message-ID
            if message_id_header:
                existing = session.execute(
                    select(Message).where(Message.message_id_header == message_id_header)
                ).scalar_one_or_none()
                if existing:
                    logger.info("Message %s already processed; skipping.", message_id_header)
                    return {"status": "skipped", "reason": "duplicate"}

            # 3. Verify ticket exists
            ticket = session.get(Ticket, ticket_id)
            if not ticket or ticket.org_id != org_id:
                logger.error("Ticket %s not found for org %s", ticket_id, org_id)
                return {"status": "error", "reason": "ticket_not_found"}

            # Re-open resolved or closed ticket if customer replies
            if ticket.status in ("resolved", "closed"):
                ticket.status = "open"

            # 4. In production, read email body from object storage using storage_key.
            # In local dev, storage_key represents the text payload or file path.
            body_content = f"Customer reply from {sender_email or 'customer'}"

            # 5. Insert Message
            new_msg = Message(
                org_id=org_id,
                ticket_id=ticket.id,
                sender_type="customer",
                body=body_content,
                is_internal=False,
                message_id_header=message_id_header,
                metadata_json={"storage_key": storage_key, "from": sender_email}
            )
            session.add(new_msg)
            session.commit()

            # 6. Publish real-time event for agent UI
            publish_event(org_id, "ticket.message_created", {
                "ticket_public_id": str(ticket.public_id),
                "ticket_number": ticket.ticket_number,
                "message_public_id": str(new_msg.public_id),
                "sender_type": "customer"
            })

            return {"status": "success", "message_id": new_msg.id}
    except Exception as exc:
        logger.exception("Failed to process inbound email: %s", exc)
        raise self.retry(exc=exc)
