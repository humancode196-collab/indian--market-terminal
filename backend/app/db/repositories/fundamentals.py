"""Fundamentals repository — DB operations for fundamentals, statement periods,
shareholding, announcements, and index constituents.

Uses SQLAlchemy Core/ORM. No sibling module imports.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Announcements,
    Fundamentals,
    IndexConstituents,
    Shareholding,
    StatementPeriods,
)


async def get_fundamentals(instrument_id: str) -> dict | None:
    """Fetch fundamentals record for instrument, or None if not found."""
    async with AsyncSession() as session:
        result = await session.execute(
            select(Fundamentals).where(Fundamentals.instrument_id == instrument_id)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return {
            "instrument_id": row.instrument_id,
            "name": row.name,
            "isin": row.isin,
            "sector": row.sector,
            "description": row.description,
            "market_cap": str(row.market_cap) if row.market_cap else None,
            "pe_ttm": str(row.pe_ttm) if row.pe_ttm else None,
            "roe_ttm_pct": str(row.roe_ttm_pct) if row.roe_ttm_pct else None,
            "week52_high": str(row.week52_high) if row.week52_high else None,
            "week52_low": str(row.week52_low) if row.week52_low else None,
            "source": row.source,
            "as_of": row.as_of,
            "synthetic": row.synthetic,
            "updated_at": row.updated_at,
        }


async def get_statement_periods(
    instrument_id: str, period_type: str | None = None
) -> list[dict]:
    """Fetch statement periods for an instrument, optionally filtered by period_type."""
    async with AsyncSession() as session:
        stmt = select(StatementPeriods).where(
            StatementPeriods.instrument_id == instrument_id
        )
        if period_type:
            stmt = stmt.where(StatementPeriods.period_type == period_type)
        result = await session.execute(stmt)
        rows = result.scalars().all()
        return [
            {
                "period_end": r.period_end.isoformat() if hasattr(r.period_end, "isoformat") else str(r.period_end),
                "period_type": r.period_type,
                "basis": r.basis,
                "audited": r.audited,
                "revenue": str(r.revenue) if r.revenue is not None else None,
                "operating_profit": (
                    str(r.operating_profit) if r.operating_profit is not None else None
                ),
                "net_profit": str(r.net_profit) if r.net_profit is not None else None,
                "diluted_eps": (
                    str(r.diluted_eps) if r.diluted_eps is not None else None
                ),
                "total_equity": (
                    str(r.total_equity) if r.total_equity is not None else None
                ),
                "total_debt": str(r.total_debt) if r.total_debt is not None else None,
                "as_of": r.as_of.isoformat() if hasattr(r.as_of, "isoformat") else str(r.as_of),
            }
            for r in rows
        ]


async def get_shareholding(
    instrument_id: str, quarter: str | None = None
) -> list[dict]:
    """Fetch shareholding data for an instrument, optionally filtered by quarter."""
    async with AsyncSession() as session:
        stmt = select(Shareholding).where(
            Shareholding.instrument_id == instrument_id
        )
        if quarter:
            stmt = stmt.where(Shareholding.quarter == quarter)
        result = await session.execute(stmt)
        rows = result.scalars().all()
        return [
            {
                "quarter": r.quarter,
                "promoted_holders": r.promoted_holders,
                "institutional_holders": r.institutional_holders,
                "public_holders": r.public_holders,
                "promoted_pct": str(r.promoted_pct) if r.promoted_pct else None,
                "institutional_pct": str(r.institutional_pct) if r.institutional_pct else None,
                "public_pct": str(r.public_pct) if r.public_pct else None,
                "as_of": r.as_of.isoformat() if hasattr(r.as_of, "isoformat") else str(r.as_of),
            }
            for r in rows
        ]


async def get_announcements(
    instrument_id: str, after_date: date | None = None
) -> list[dict]:
    """Fetch announcements for an instrument, optionally filtered by date."""
    async with AsyncSession() as session:
        stmt = select(Announcements).where(
            Announcements.instrument_id == instrument_id
        )
        if after_date:
            stmt = stmt.where(Announcements.announcement_date >= after_date)
        result = await session.execute(stmt)
        rows = result.scalars().all()
        return [
            {
                "id": r.id,
                "announcement_date": r.announcement_date.isoformat()
                if hasattr(r.announcement_date, "isoformat")
                else str(r.announcement_date),
                "title": r.title,
                "content_type": r.content_type,
                "link": r.link,
                "source": r.source,
            }
            for r in rows
        ]


async def upsert_fundamentals(
    instrument_id: str,
    name: str,
    isin: str,
    sector: str | None,
    description: str | None,
    market_cap: float | None,
    pe_ttm: float | None,
    roe_ttm_pct: float | None,
    week52_high: float | None,
    week52_low: float | None,
    source: str,
    as_of: datetime,
    synthetic: bool = False,
) -> None:
    """Upsert fundamentals record (idempotent)."""
    async with AsyncSession() as session:
        # Check if record exists
        result = await session.execute(
            select(Fundamentals).where(
                Fundamentals.instrument_id == instrument_id
            )
        )
        row = result.scalar_one_or_none()

        if row:
            # Update existing
            row.name = name
            row.isin = isin
            row.sector = sector
            row.description = description
            row.market_cap = market_cap
            row.pe_ttm = pe_ttm
            row.roe_ttm_pct = roe_ttm_pct
            week52_high_val = week52_high
            week52_low_val = week52_low
            row.week52_high = week52_high_val if week52_high_val is not None else row.week52_high
            row.week52_low = week52_low_val if week52_low_val is not None else row.week52_low
            row.source = source
            row.as_of = as_of
            row.synthetic = synthetic
            row.updated_at = datetime.now()
        else:
            # Insert new
            from app.db.models import Fundamentals as F

            new_row = F(
                instrument_id=instrument_id,
                name=name,
                isin=isin,
                sector=sector,
                description=description,
                market_cap=market_cap,
                pe_ttm=pe_ttm,
                roe_ttm_pct=roe_ttm_pct,
                week52_high=week52_high_val,
                week52_low=week52_low_val,
                source=source,
                as_of=as_of,
                synthetic=synthetic,
            )
            session.add(new_row)

        await session.commit()


async def upsert_statement_periods(
    instrument_id: str,
    periods: list[dict],
) -> None:
    """Upsert statement periods for an instrument (idempotent)."""
    async with AsyncSession() as session:
        # Delete existing periods for this instrument
        await session.execute(
            stmt := """DELETE FROM statement_periods WHERE instrument_id = :instrument_id""",
            {"instrument_id": instrument_id},
        )

        # Insert new periods
        for p in periods:
            sp = StatementPeriods(
                instrument_id=instrument_id,
                period_end=date.fromisoformat(p["period_end"]),
                period_type=p["period_type"],
                basis=p["basis"],
                audited=p.get("audited", False),
                revenue=p.get("revenue"),
                operating_profit=p.get("operating_profit"),
                net_profit=p.get("net_profit"),
                diluted_eps=p.get("diluted_eps"),
                total_equity=p.get("total_equity"),
                total_debt=p.get("total_debt"),
                as_of=date.fromisoformat(p["as_of"]) if isinstance(p.get("as_of"), str) else p.get("as_of", date.today()),
            )
            session.add(sp)

        await session.commit()


async def upsert_shareholding(
    instrument_id: str,
    quarter: str,
    promoted_holders: int | None,
    institutional_holders: int | None,
    public_holders: int | None,
    promoted_pct: float | None,
    institutional_pct: float | None,
    public_pct: float | None,
    as_of: date,
) -> None:
    """Upsert shareholding record (idempotent)."""
    async with AsyncSession() as session:
        # Check if record exists for this instrument+quarter+as_of
        result = await session.execute(
            select(Shareholding).where(
                Shareholding.instrument_id == instrument_id,
                Shareholding.quarter == quarter,
                Shareholding.as_of == as_of,
            )
        )
        row = result.scalar_one_or_none()

        if row:
            # Update
            row.promoted_holders = promoted_holders
            row.institutional_holders = institutional_holders
            row.public_holders = public_holders
            row.promoted_pct = promoted_pct
            row.institutional_pct = institutional_pct
            row.public_pct = public_pct
        else:
            # Insert
            from app.db.models import Shareholding as SH

            new_row = SH(
                instrument_id=instrument_id,
                quarter=quarter,
                promoted_holders=promoted_holders,
                institutional_holders=institutional_holders,
                public_holders=public_holders,
                promoted_pct=promoted_pct,
                institutional_pct=institutional_pct,
                public_pct=public_pct,
                as_of=as_of,
            )
            session.add(new_row)

        await session.commit()


async def upsert_announcements(
    instrument_id: str,
    announcements: list[dict],
) -> None:
    """Upsert announcements for an instrument (idempotent)."""
    async with AsyncSession() as session:
        # Delete existing announcements for this instrument
        await session.execute(
            stmt := """DELETE FROM announcements WHERE instrument_id = :instrument_id""",
            {"instrument_id": instrument_id},
        )

        # Insert new announcements
        for a in announcements:
            ann = Announcements(
                instrument_id=instrument_id,
                announcement_date=datetime.strptime(
                    a["announcement_date"], "%Y-%m-%d"
                ).date(),
                title=a["title"],
                content_type=a.get("content_type"),
                link=a.get("link"),
                source=a["source"],
            )
            session.add(ann)

        await session.commit()


async def get_index_constituents(
    instrument_id: str, snapshot_date: date | None = None
) -> list[dict] | None:
    """Fetch point-in-time index constituents for an instrument."""
    async with AsyncSession() as session:
        stmt = select(IndexConstituents).where(
            IndexConstituents.instrument_id == instrument_id
        )
        if snapshot_date:
            stmt = stmt.where(IndexConstituents.snapshot_date == snapshot_date)
        result = await session.execute(stmt)
        rows = result.scalars().all()
        if not rows:
            return None
        return [
            {
                "index_name": r.index_name,
                "constituent_symbol": r.constituent_symbol,
                "is_constituent": r.is_constituent,
                "added_at": (
                    r.added_at.isoformat() if hasattr(r.added_at, "isoformat") else str(r.added_at)
                    if r.added_at
                    else None
                ),
                "removed_at": (
                    r.removed_at.isoformat() if hasattr(r.removed_at, "isoformat") else str(r.removed_at)
                    if r.removed_at
                    else None
                ),
            }
            for r in rows
        ]