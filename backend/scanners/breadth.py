"""Sector-flow/breadth strip grouped from ``snap:*`` quotes.

Only quotes with a usable ``prev_close`` contribute to breadth and average
change. Unmapped instruments are grouped under ``Unclassified``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

import sqlalchemy as sa

from scanners.bars import validate_instrument_id
from scanners.snapshots import SnapshotQuote

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

UNCLASSIFIED_SECTOR = "Unclassified"
_PCT_Q = Decimal("0.01")
_HUNDRED = Decimal("100")
_ZERO = Decimal("0")

_SECTOR_MAP_ACTIVE_SQL = sa.text(
    """
    SELECT instrument_id, sector
    FROM instruments
    WHERE sector IS NOT NULL
      AND sector <> ''
      AND active IS TRUE
    ORDER BY instrument_id ASC
    """
)
_SECTOR_MAP_ALL_SQL = sa.text(
    """
    SELECT instrument_id, sector
    FROM instruments
    WHERE sector IS NOT NULL
      AND sector <> ''
    ORDER BY instrument_id ASC
    """
)


def _pct(value: Decimal) -> Decimal:
    return value.quantize(_PCT_Q, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class SectorBreadth:
    """One sector row for the breadth strip, sorted strongest first."""

    sector: str
    total: int
    advances: int
    declines: int
    unchanged: int
    advance_pct: Decimal
    avg_change_pct: Decimal


@dataclass(slots=True)
class _Accumulator:
    total: int = 0
    advances: int = 0
    declines: int = 0
    unchanged: int = 0
    change_sum: Decimal = _ZERO


async def load_sector_map(
    session: AsyncSession, *, active_only: bool = True
) -> dict[str, str]:
    """Read-only map of ``instrument_id -> sector`` from ``instruments``."""
    stmt = _SECTOR_MAP_ACTIVE_SQL if active_only else _SECTOR_MAP_ALL_SQL
    result = await session.execute(stmt)
    sector_map: dict[str, str] = {}
    for row in result.all():
        instrument_id = validate_instrument_id(str(row.instrument_id))
        if row.sector is None:
            continue
        sector = str(row.sector).strip()
        if sector:
            sector_map[instrument_id] = sector
    return sector_map


def build_breadth_strip(
    quotes: Iterable[SnapshotQuote],
    sector_by_instrument: Mapping[str, str | None],
) -> tuple[SectorBreadth, ...]:
    """Aggregate advances/declines and average change by sector."""
    buckets: dict[str, _Accumulator] = {}
    seen: set[str] = set()
    for quote in quotes:
        if not isinstance(quote, SnapshotQuote):
            raise ValueError("Only SnapshotQuote instances are accepted")
        if quote.instrument_id in seen:
            raise ValueError(f"Duplicate quote for {quote.instrument_id}")
        seen.add(quote.instrument_id)
        if quote.prev_close is None:
            continue
        change_pct = (
            (quote.ltp - quote.prev_close) / quote.prev_close * _HUNDRED
        )
        raw_sector = sector_by_instrument.get(quote.instrument_id)
        sector = (
            raw_sector.strip()
            if isinstance(raw_sector, str) and raw_sector.strip()
            else UNCLASSIFIED_SECTOR
        )
        acc = buckets.setdefault(sector, _Accumulator())
        acc.total += 1
        if quote.ltp > quote.prev_close:
            acc.advances += 1
        elif quote.ltp < quote.prev_close:
            acc.declines += 1
        else:
            acc.unchanged += 1
        acc.change_sum += change_pct

    rows = [
        SectorBreadth(
            sector=sector,
            total=acc.total,
            advances=acc.advances,
            declines=acc.declines,
            unchanged=acc.unchanged,
            advance_pct=_pct(
                Decimal(acc.advances) * _HUNDRED / Decimal(acc.total)
            ),
            avg_change_pct=_pct(acc.change_sum / Decimal(acc.total)),
        )
        for sector, acc in buckets.items()
    ]
    rows.sort(key=lambda row: (-row.avg_change_pct, row.sector))
    return tuple(rows)


__all__ = [
    "UNCLASSIFIED_SECTOR",
    "SectorBreadth",
    "build_breadth_strip",
    "load_sector_map",
]
