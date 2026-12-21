from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

async def next_ticket_number(session: AsyncSession, org_id: int) -> int:
    """Atomic race-free ticket numbering per organization.
    Never uses MAX()+1.
    """
    row = await session.execute(
        text("""
            INSERT INTO org_counters (org_id, next_ticket_number) VALUES (:o, 2)
            ON CONFLICT (org_id) DO UPDATE
              SET next_ticket_number = org_counters.next_ticket_number + 1
            RETURNING next_ticket_number - 1
        """),
        {"o": org_id}
    )
    return row.scalar_one()
