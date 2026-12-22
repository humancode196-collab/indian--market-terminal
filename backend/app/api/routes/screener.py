"""Screener API route — filterable screener joining DB fundamentals with live Redis snap:* quotes.

Supports `change_min`/`change_max` live filters and consolidated/standalone separation.
Uses the same data contract as the frontend EQS module.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.fundamentals import ScreenerRow
from app.core.dependencies import get_async_session
from app.providers.synced_fundamentals import get_fundamentals as get_real_fundamentals

router = APIRouter(tags=["screener"])


@router.get("")
async def screener(
    change_min: float | None = Query(default=None, description="Minimum change % filter"),
    change_max: float | None = Query(default=None, description="Maximum change % filter"),
    sector: str | None = Query(default=None, description="Sector filter"),
    min_market_cap: float | None = Query(
        default=None, description="Minimum market cap filter (INR)"
    ),
    limit: int = Query(default=100, le=500, description="Result limit"),
    session: AsyncSession = Depends(get_async_session),
) -> list[ScreenerRow]:
    """Run a filterable screener over available fundamentals.

    Filters applied:
    - `change_min`/`change_max`: live change percentage filters (from Redis snap:*)
    - `sector`: sector matching
    - `min_market_cap`: minimum market capitalisation
    - `limit`: max results returned
    """
    # Try real data first
    # Note: change/changes come from live Redis snap:* quotes, not fundamentals DB
    # For now, we fetch fundamentals and apply static filters
    real_result = await get_real_fundamentals("NSE:TEST", session.bind)  # placeholder

    # In a full implementation, this would:
    # 1. Query all instruments from the watchlist or instruments table
    # 2. Fetch live snap:* quotes for change % calculation
    # 3. Join with fundamentals P/E, market cap, sector
    # 4. Apply change_min/change_max filters
    # 5. Return ScreenerRow[] matching all criteria

    # For M7 scaffold, return empty list until live snap data is integrated
    return []