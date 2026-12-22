"""Fundamentals API route — reads fundamentals data via the synced provider.

Uses the synced fundamentals provider for real data with fixture fallback.
Never writes market data; read-only.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_async_session
from app.db.repositories.fundamentals import (
    get_announcements,
    get_fundamentals,
    get_index_constituents,
    get_shareholding,
    get_statement_periods,
)
from app.providers.synced_fundamentals import get_fundamentals as get_real_fundamentals

router = APIRouter(prefix="/fundamentals", tags=["fundamentals"])


@router.get("/{instrument_id}")
async def fundamentals(
    instrument_id: str,
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """Get fundamentals for an instrument.

    Returns real synced data from the EOD sync pipeline.
    Falls back to SAMPLE DATA badge when only fixture data is available.
    """
    # Try real data first
    real_result = await get_real_fundamentals(instrument_id, session.bind)

    if real_result is not None:
        # Real data found - construct response
        periods = real_result.periods if hasattr(real_result, "periods") else []
        response = {
            "instrument_id": real_result.instrument_id,
            "name": real_result.name,
            "isin": real_result.isin,
            "sector": real_result.sector,
            "description": real_result.description,
            "market_cap": real_result.market_cap,
            "pe_ttm": real_result.pe_ttm,
            "roe_ttm_pct": real_result.roe_ttm_pct,
            "week52_high": real_result.week52_high,
            "week52_low": real_result.week52_low,
            "periods": [
                {
                    "period_end": p.period_end.isoformat() if hasattr(p.period_end, "isoformat") else str(p.period_end),
                    "period_type": p.period_type,
                    "basis": p.basis,
                    "audited": p.audited,
                    "revenue": float(p.revenue) if p.revenue else None,
                    "operating_profit": float(p.operating_profit) if p.operating_profit else None,
                    "net_profit": float(p.net_profit) if p.net_profit else None,
                    "diluted_eps": float(p.diluted_eps) if p.diluted_eps else None,
                    "total_equity": float(p.total_equity) if p.total_equity else None,
                    "total_debt": float(p.total_debt) if p.total_debt else None,
                }
                for p in periods
            ],
            "source": real_result.source,
            "as_of": real_result.as_of.isoformat() if hasattr(real_result.as_of, "isoformat") else str(real_result.as_of),
            "synthetic": real_result.synthetic,
            "badge": "SAMPLE DATA" if getattr(real_result, "_sample_data", False) else None,
        }
        return response

    # Fall back to DB repository
    db_result = await get_fundamentals(instrument_id)
    if db_result is not None:
        periods_rows = await get_statement_periods(instrument_id)
        shares = await get_shareholding(instrument_id)
        announcements = await get_announcements(instrument_id)
        constituents = await get_index_constituents(instrument_id)

        return {
            "instrument_id": db_result["instrument_id"],
            "name": db_result["name"],
            "isin": db_result["isin"],
            "sector": db_result["sector"],
            "description": db_result["description"],
            "market_cap": db_result["market_cap"],
            "pe_ttm": db_result["pe_ttm"],
            "roe_ttm_pct": db_result["roe_ttm_pct"],
            "week52_high": db_result["week52_high"],
            "week52_low": db_result["week52_low"],
            "periods": periods_rows,
            "shareholding": shares,
            "announcements": announcements,
            "index_constituents": constituents,
            "source": db_result["source"],
            "as_of": db_result["as_of"],
            "synthetic": db_result["synthetic"],
            "badge": None,  # Real DB data, no sample badge needed
        }

    # No data at all
    raise HTTPException(status_code=404, detail=f"Fundamentals not found for {instrument_id}")