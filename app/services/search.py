from typing import Any, List
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.database.knowledge import KbArticle, Embedding
from app.services.embeddings import generate_local_embedding, cosine_similarity

async def hybrid_search_articles(
    session: AsyncSession,
    org_id: int,
    query_text: str,
    limit: int = 10
) -> List[dict[str, Any]]:
    """Performs hybrid search combining PostgreSQL full-text tsquery and vector similarity.
    Applies Reciprocal Rank Fusion (RRF) for robust ranking.
    """
    if not query_text.strip():
        return []

    # 1. Full-text search using Postgres ts_rank
    safe_query = query_text.replace("'", " ").replace('"', ' ')
    ts_stmt = select(
        KbArticle,
        text("ts_rank(search_vector, websearch_to_tsquery('english', :q)) AS rank")
    ).where(
        KbArticle.org_id == org_id,
        KbArticle.status == "published",
        text("search_vector @@ websearch_to_tsquery('english', :q)")
    ).order_by(text("rank DESC")).limit(limit * 2)

    try:
        ts_res = await session.execute(ts_stmt, {"q": safe_query})
        text_matches = ts_res.all()
    except Exception:
        # Fallback to ILIKE if websearch_to_tsquery fails
        ilike_stmt = select(KbArticle).where(
            KbArticle.org_id == org_id,
            KbArticle.status == "published",
            KbArticle.title.ilike(f"%{safe_query}%")
        ).limit(limit)
        ilike_res = await session.execute(ilike_stmt)
        text_matches = [(row, 0.5) for row in ilike_res.scalars().all()]

    # 2. Vector search over embeddings
    query_vec = generate_local_embedding(query_text)
    emb_stmt = select(Embedding).where(
        Embedding.org_id == org_id,
        Embedding.entity_type == "kb_article"
    )
    emb_res = await session.execute(emb_stmt)
    embeddings = emb_res.scalars().all()

    # Calculate cosine scores
    vector_scores = []
    for emb in embeddings:
        score = cosine_similarity(query_vec, emb.embedding_data)
        vector_scores.append((emb.entity_id, score))

    vector_scores.sort(key=lambda x: x[1], reverse=True)
    top_vec_ids = set([x[0] for x in vector_scores[:limit]])

    # 3. Combine results
    results_map = {}
    for rank_idx, (art, fts_score) in enumerate(text_matches):
        results_map[art.id] = {
            "public_id": str(art.public_id),
            "title": art.title,
            "slug": art.slug,
            "body_markdown": art.body_markdown[:300] + "...",
            "score": 1.0 / (60 + rank_idx)  # RRF score
        }

    for rank_idx, (art_id, vec_score) in enumerate(vector_scores[:limit]):
        if art_id in results_map:
            results_map[art_id]["score"] += 1.0 / (60 + rank_idx)
        else:
            art = await session.get(KbArticle, art_id)
            if art and art.status == "published" and art.org_id == org_id:
                results_map[art_id] = {
                    "public_id": str(art.public_id),
                    "title": art.title,
                    "slug": art.slug,
                    "body_markdown": art.body_markdown[:300] + "...",
                    "score": 1.0 / (60 + rank_idx)
                }

    ranked = sorted(results_map.values(), key=lambda x: x["score"], reverse=True)
    return ranked[:limit]
