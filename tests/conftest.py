import pytest
from app.db.session import AsyncSessionLocal

@pytest.fixture
async def db_session():
    """Yields clean async DB session."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
