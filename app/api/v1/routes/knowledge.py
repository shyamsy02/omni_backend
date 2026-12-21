import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.dependencies import get_current_member, get_db
from app.models.database.foundation import Member
from app.models.database.knowledge import KbCollection, KbArticle
from app.services.search import hybrid_search_articles

router = APIRouter(prefix="/knowledge", tags=["Knowledge Base & Search"])

class CollectionCreateRequest(BaseModel):
    name: str
    slug: str
    description: str | None = None

class ArticleCreateRequest(BaseModel):
    collection_id: int
    title: str
    slug: str
    body_markdown: str
    status: str = "published"

@router.get("/collections")
async def list_collections(
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Lists KB collections for the member's organization."""
    stmt = select(KbCollection).where(KbCollection.org_id == current_member.org_id)
    result = await db.execute(stmt)
    return result.scalars().all()

@router.post("/collections", status_code=status.HTTP_201_CREATED)
async def create_collection(
    req: CollectionCreateRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Creates a new knowledge base collection."""
    col = KbCollection(
        org_id=current_member.org_id,
        name=req.name,
        slug=req.slug.lower(),
        description=req.description
    )
    db.add(col)
    await db.flush()
    return col

@router.post("/articles", status_code=status.HTTP_201_CREATED)
async def create_article(
    req: ArticleCreateRequest,
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Creates an article and updates its full-text search vector."""
    art = KbArticle(
        org_id=current_member.org_id,
        collection_id=req.collection_id,
        title=req.title,
        slug=req.slug.lower(),
        body_markdown=req.body_markdown,
        status=req.status
    )
    db.add(art)
    await db.flush()

    # Update tsvector
    await db.execute(
        text("""
            UPDATE kb_articles
            SET search_vector = to_tsvector('english', :title || ' ' || :body)
            WHERE id = :id
        """),
        {"title": art.title, "body": art.body_markdown, "id": art.id}
    )

    return art

@router.get("/search")
async def search_articles(
    q: str = Query(..., min_length=1),
    limit: int = Query(default=10, ge=1, le=50),
    current_member: Member = Depends(get_current_member),
    db: AsyncSession = Depends(get_db)
):
    """Hybrid search endpoint combining pgvector cosine similarity and tsvector full-text search."""
    results = await hybrid_search_articles(db, current_member.org_id, q, limit=limit)
    return results
