"""News filings repository — DB operations for news_filings table.

Read-only: queries press releases and circulars synced by eod_sync.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select

from app.db.engine import AsyncSessionLocal
from app.db.models import NewsFilings


async def get_news_filings(
    *,
    from_date: date | None = None,
    to_date: date | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Fetch news filings ordered by published_date descending.

    Optionally filters by published_date range. Returns up to ``limit`` rows.
    """
    stmt = select(NewsFilings).order_by(NewsFilings.published_date.desc())
    if from_date is not None:
        stmt = stmt.where(NewsFilings.published_date >= from_date)
    if to_date is not None:
        stmt = stmt.where(NewsFilings.published_date <= to_date)
    stmt = stmt.limit(limit)

    async with AsyncSessionLocal() as session:
        result = await session.execute(stmt)
        rows = result.scalars().all()
        return [
            {
                "headline": row.headline,
                "content_type": row.content_type,
                "link": row.link,
                "source": row.source,
                "published_date": row.published_date.isoformat(),
                "category": row.category,
            }
            for row in rows
        ]
