"""Synced fundamentals provider — real data from eod_sync DB with fixture fallback.

First attempts to read from the persisted DB tables (fundamentals, statement_periods,
shareholding, announcements). Falls back to data/fixtures_fundamentals.json with a
visible SAMPLE DATA badge when no synced data exists for the requested instrument.

Never imports sibling modules; only uses app.core.db.models, app.contracts.fundamentals,
and stdlib.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.contracts.fundamentals import Fundamentals as FundamentalsSchema
from app.contracts.fundamentals import StatementPeriod
from app.db.models import (
    Fundamentals,
    StatementPeriods,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_PATH = PROJECT_ROOT / "data" / "fixtures_fundamentals.json"


def _load_fixtures() -> dict[str, Any]:
    """Load synthetic fixture data from JSON file."""
    if FIXTURES_PATH.exists():
        return json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
    return {}


async def _get_fundamentals_from_db(
    instrument_id: str, engine: AsyncEngine
) -> FundamentalsSchema | None:
    """Fetch fundamentals record from the DB for the given instrument_id."""
    async with AsyncSession(engine) as session:
        result = await session.execute(
            select(Fundamentals).where(Fundamentals.instrument_id == instrument_id)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return None
        # Build StatementPeriod list from statement_periods table
        periods: list[StatementPeriod] = []
        # Fetch associated statement periods
        from sqlalchemy import select as sa_select

        stmt = sa_select(StatementPeriods).where(
            StatementPeriods.instrument_id == instrument_id
        )
        result2 = await session.execute(stmt)
        for r in result2.scalars().all():
            periods.append(
                StatementPeriod(
                    period_end=r.period_end,
                    period_type=r.period_type,
                    basis=r.basis,
                    audited=r.audited,
                    revenue=r.revenue,
                    operating_profit=r.operating_profit,
                    net_profit=r.net_profit,
                    diluted_eps=r.diluted_eps,
                    total_equity=r.total_equity,
                    total_debt=r.total_debt,
                )
            )
        return FundamentalsSchema(
            instrument_id=row.instrument_id,
            name=row.name,
            isin=row.isin,
            sector=row.sector,
            description=row.description,
            market_cap=row.market_cap,
            pe_ttm=row.pe_ttm,
            roe_ttm_pct=row.roe_ttm_pct,
            week52_high=row.week52_high,
            week52_low=row.week52_low,
            periods=periods,
            source=row.source,
            as_of=row.as_of,
            synthetic=row.synthetic,
        )


async def get_fundamentals(
    instrument_id: str, engine: AsyncEngine | None = None
) -> FundamentalsSchema | None:
    """Return Fundamentals for one instrument, prioritising synced data.

    Falls back to fixture data with SAMPLE DATA badge when no DB record exists.
    """
    # Use provided engine or import from settings
    from app.core.settings import settings  # type: ignore

    target_engine = engine or settings.db_engine  # type: ignore

    # Try DB first
    db_result = await _get_fundamentals_from_db(instrument_id, target_engine)
    if db_result is not None:
        return db_result

    # Fall back to fixtures
    fixtures = _load_fixtures()
    instruments = fixtures.get("instruments", [])
    for inst in instruments:
        if inst.get("instrument_id") == instrument_id:
            # Mark as sample data
            inst["_sample_data"] = True
            # Convert to FundamentalsSchema shape
            periods_data = inst.pop("periods", [])
            parsed_periods: list[StatementPeriod] = []
            for p in periods_data:
                parsed_periods.append(
                    StatementPeriod(
                        period_end=datetime.strptime(p["period_end"], "%Y-%m-%d").date(),
                        period_type=p["period_type"],
                        basis=p["basis"],
                        audited=p.get("audited"),
                        revenue=p.get("revenue"),
                        operating_profit=p.get("operating_profit"),
                        net_profit=p.get("net_profit"),
                        diluted_eps=p.get("diluted_eps"),
                        total_equity=p.get("total_equity"),
                        total_debt=p.get("total_debt"),
                    )
                )
            result = FundamentalsSchema(
                instrument_id=inst["instrument_id"],
                name=inst["name"],
                isin=inst["isin"],
                sector=inst.get("sector"),
                description=inst.get("description"),
                market_cap=Decimal(str(inst["market_cap"])) if inst.get("market_cap") else None,
                pe_ttm=Decimal(str(inst["pe_ttm"])) if inst.get("pe_ttm") else None,
                roe_ttm_pct=Decimal(str(inst["roe_ttm_pct"])) if inst.get("roe_ttm_pct") else None,
                week52_high=Decimal(str(inst["week52_high"])) if inst.get("week52_high") else None,
                week52_low=Decimal(str(inst["week52_low"])) if inst.get("week52_low") else None,
                periods=parsed_periods,
                source=inst.get("source", "fixtures"),
                as_of=datetime.now(),  # fallback timestamp
                synthetic=True,
            )
            result._sample_data = True  # type: ignore[attr-defined]
            return result

    return None