import datetime
import logging
from sqlalchemy import delete, select, text
from app.db.sync_session import SyncSession
from app.models.database.chat import ChatSession, ChatMessage
from app.models.database.foundation import AuditLog
from app.models.database.integrations import RetentionPolicy
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

@celery_app.task
def purge_expired_data_task():
    """Purges chat sessions, messages, and audit logs past organization retention thresholds."""
    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        with SyncSession() as session:
            policies = session.execute(select(RetentionPolicy)).scalars().all()
            for pol in policies:
                # 1. Purge expired chats
                chat_cutoff = now - datetime.timedelta(days=pol.chat_retention_days)
                session.execute(
                    text("SELECT set_config('app.current_org', :o, true)"),
                    {"o": str(pol.org_id)}
                )
                session.execute(
                    delete(ChatSession).where(
                        ChatSession.org_id == pol.org_id,
                        ChatSession.status == "closed",
                        ChatSession.created_at < chat_cutoff
                    )
                )

                # 2. Purge expired audit logs
                audit_cutoff = now - datetime.timedelta(days=pol.audit_retention_days)
                session.execute(
                    delete(AuditLog).where(
                        AuditLog.org_id == pol.org_id,
                        AuditLog.created_at < audit_cutoff
                    )
                )

            session.commit()
            logger.info("Successfully executed scheduled retention purge.")
            return {"status": "success"}
    except Exception as exc:
        logger.exception("Error during retention purge task: %s", exc)
        return {"status": "error", "error": str(exc)}
