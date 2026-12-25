"""News filings API route — reads press releases and circulars from DB.

Read-only: never writes market data.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.engine import get_session
from app.db.repositories.filings import get_news_filings

router = APIRouter(prefix="/filings", tags=["filings"])


def _parse_date(value: str | None) -> date | None:
    if value is None:
        return None
    return date.fromisoformat(value)


@router.get("")
async def news_filings(
    from_date: str | None = Query(
        None, description="Start date (YYYY-MM-DD)"
    ),
    to_date: str | None = Query(None, description="End date (YYYY-MM-DD)"),
    limit: int = Query(100, ge=1, le=500, description="Max rows to return"),
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, Any]:
    """Get news filings (press releases + circulars) ordered by date desc."""
    start = _parse_date(from_date)
    end = _parse_date(to_date)
    rows = await get_news_filings(from_date=start, to_date=end, limit=limit)
    return {
        "items": rows,
        "count": len(rows),
        "as_of": datetime.utcnow().isoformat(),
    }
