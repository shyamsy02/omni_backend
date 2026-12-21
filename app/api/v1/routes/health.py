from fastapi import APIRouter, Depends, status, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
import redis.asyncio as aioredis
from app.core.config import settings
from app.api.v1.dependencies import get_db

router = APIRouter(tags=["Health & Readiness"])

@router.get("/health", status_code=status.HTTP_200_OK)
async def health_check():
    """Liveness probe."""
    return {"status": "ok", "service": "taskomni-backend"}

@router.get("/ready", status_code=status.HTTP_200_OK)
async def readiness_check(
    response: Response,
    db: AsyncSession = Depends(get_db)
):
    """Readiness probe checking live Postgres and Redis connectivity."""
    checks = {
        "postgres": False,
        "redis": False
    }

    # 1. Check PostgreSQL
    try:
        result = await db.execute(text("SELECT 1"))
        if result.scalar_one() == 1:
            checks["postgres"] = True
    except Exception as exc:
        checks["postgres_error"] = str(exc)

    # 2. Check Redis
    try:
        r = aioredis.from_url(settings.REDIS_CACHE_URL, decode_responses=True)
        await r.ping()
        await r.aclose()
        checks["redis"] = True
    except Exception as exc:
        checks["redis_error"] = str(exc)

    is_ready = checks["postgres"]
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if is_ready else "not_ready",
        "checks": checks
    }
