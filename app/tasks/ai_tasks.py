import logging
from sqlalchemy import select, text
from app.db.sync_session import SyncSession
from app.models.database.knowledge import KbArticle, Embedding
from app.services.embeddings import compute_content_hash, generate_local_embedding
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

@celery_app.task(bind=True, max_retries=2, default_retry_delay=30)
def index_kb_article_embedding_task(self, org_id: int, article_id: int):
    """Generates embedding for a KB article asynchronously in Celery."""
    try:
        with SyncSession() as session:
            session.execute(
                text("SELECT set_config('app.current_org', :o, true)"),
                {"o": str(org_id)}
            )

            article = session.get(KbArticle, article_id)
            if not article or article.org_id != org_id:
                return {"status": "error", "reason": "article_not_found"}

            combined_text = f"{article.title}\n{article.body_markdown}"
            new_hash = compute_content_hash(combined_text)

            # Check if embedding already exists and hash matches
            existing = session.execute(
                select(Embedding).where(
                    Embedding.org_id == org_id,
                    Embedding.entity_type == "kb_article",
                    Embedding.entity_id == article.id
                )
            ).scalar_one_or_none()

            if existing and existing.content_hash == new_hash:
                logger.info("Article %s content unchanged, skipping embedding.", article_id)
                return {"status": "skipped", "reason": "content_unchanged"}

            # Compute embedding
            vec = generate_local_embedding(combined_text)

            if existing:
                existing.content_hash = new_hash
                existing.embedding_data = vec
            else:
                new_emb = Embedding(
                    org_id=org_id,
                    entity_type="kb_article",
                    entity_id=article.id,
                    content_hash=new_hash,
                    embedding_data=vec
                )
                session.add(new_emb)

            session.commit()
            return {"status": "indexed", "article_id": article_id}
    except Exception as exc:
        logger.exception("Failed to index article embedding: %s", exc)
        raise self.retry(exc=exc)
