"""Sector-flow/breadth strip and read-only sector map tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from scanners.breadth import (
    UNCLASSIFIED_SECTOR,
    SectorBreadth,
    build_breadth_strip,
    load_sector_map,
)
from scanners.snapshots import SnapshotQuote

T0 = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)


def make_quote(
    instrument: str,
    ltp: str,
    prev_close: str | None,
) -> SnapshotQuote:
    return SnapshotQuote(
        instrument_id=instrument,
        ltp=Decimal(ltp),
        prev_close=Decimal(prev_close) if prev_close is not None else None,
        day_open=None,
        day_high=None,
        day_low=None,
        cum_volume=None,
        exchange_ts=T0,
    )


def test_build_breadth_strip_groups_sectors_and_orders_by_flow() -> None:
    quotes = [
        make_quote("NSE:TCS", "102", "100"),
        make_quote("NSE:INFY", "198", "200"),
        make_quote("NSE:WIPRO", "150", "150"),
        make_quote("NSE:HDFCBANK", "105", "100"),
        make_quote("NSE:ICICIBANK", "103", "100"),
        make_quote("NSE:RELIANCE", "101.5", "100"),
        make_quote("NSE:SBIN", "800", None),
    ]
    sectors: dict[str, str | None] = {
        "NSE:TCS": "IT",
        "NSE:INFY": "IT",
        "NSE:WIPRO": " IT ",
        "NSE:HDFCBANK": "Financial Services",
        "NSE:ICICIBANK": "Financial Services",
        "NSE:SBIN": "Financial Services",
    }
    strip = build_breadth_strip(quotes, sectors)
    assert strip == (
        SectorBreadth(
            sector="Financial Services",
            total=2,
            advances=2,
            declines=0,
            unchanged=0,
            advance_pct=Decimal("100.00"),
            avg_change_pct=Decimal("4.00"),
        ),
        SectorBreadth(
            sector=UNCLASSIFIED_SECTOR,
            total=1,
            advances=1,
            declines=0,
            unchanged=0,
            advance_pct=Decimal("100.00"),
            avg_change_pct=Decimal("1.50"),
        ),
        SectorBreadth(
            sector="IT",
            total=3,
            advances=1,
            declines=1,
            unchanged=1,
            advance_pct=Decimal("33.33"),
            avg_change_pct=Decimal("0.33"),
        ),
    )


def test_build_breadth_strip_rounds_half_up_and_handles_blank_sector() -> None:
    quotes = [
        make_quote("NSE:TCS", "100.01", "100"),
        make_quote("NSE:INFY", "100", "100"),
        make_quote("NSE:HDFCBANK", "99.99", "100"),
        make_quote("NSE:ICICIBANK", "100", "100"),
    ]
    sectors = {
        "NSE:TCS": "X",
        "NSE:INFY": "X",
        "NSE:HDFCBANK": "   ",
        "NSE:ICICIBANK": "",
    }
    strip = build_breadth_strip(quotes, sectors)
    assert [row.sector for row in strip] == ["X", UNCLASSIFIED_SECTOR]
    assert strip[0].avg_change_pct == Decimal("0.01")
    assert strip[0].advance_pct == Decimal("50.00")
    assert strip[0].advances == 1
    assert strip[0].unchanged == 1
    assert strip[1].avg_change_pct == Decimal("-0.01")
    assert strip[1].declines == 1
    assert strip[1].advance_pct == Decimal("0.00")


def test_build_breadth_strip_empty_and_validation() -> None:
    assert build_breadth_strip([], {}) == ()
    assert build_breadth_strip([make_quote("NSE:TCS", "102", None)], {}) == ()
    quote = make_quote("NSE:TCS", "102", "100")
    with pytest.raises(ValueError, match="Duplicate"):
        build_breadth_strip([quote, quote], {})
    with pytest.raises(ValueError, match="SnapshotQuote"):
        build_breadth_strip(["nope"], {})  # type: ignore[list-item]


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows


class _ReadOnlySession:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows
        self.statements: list[Any] = []

    async def execute(self, statement: Any, params: Any = None) -> _FakeResult:
        assert params is None
        sql = str(statement).upper()
        for keyword in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE"):
            assert keyword not in sql
        self.statements.append(statement)
        return _FakeResult(self._rows)


def test_load_sector_map_read_only() -> None:
    rows = [
        SimpleNamespace(instrument_id="NSE:TCS", sector="IT"),
        SimpleNamespace(instrument_id="NSE:INFY", sector=" IT "),
        SimpleNamespace(instrument_id="NSE:WIPRO", sector=None),
        SimpleNamespace(instrument_id="NSE:SBIN", sector=""),
        SimpleNamespace(instrument_id="NSE:HDFCBANK", sector="Financial Services"),
    ]
    session = _ReadOnlySession(rows)

    async def scenario() -> dict[str, str]:
        return await load_sector_map(session)  # type: ignore[arg-type]

    sector_map = asyncio.run(scenario())
    assert sector_map == {
        "NSE:TCS": "IT",
        "NSE:INFY": "IT",
        "NSE:HDFCBANK": "Financial Services",
    }
    sql = str(session.statements[0]).upper()
    assert "FROM INSTRUMENTS" in sql
    assert "SECTOR IS NOT NULL" in sql
    assert "ACTIVE IS TRUE" in sql

    async def all_rows() -> dict[str, str]:
        return await load_sector_map(
            session,  # type: ignore[arg-type]
            active_only=False,
        )

    asyncio.run(all_rows())
    assert "ACTIVE IS TRUE" not in str(session.statements[1]).upper()


def test_load_sector_map_rejects_invalid_instrument() -> None:
    session = _ReadOnlySession(
        [SimpleNamespace(instrument_id="BAD", sector="IT")]
    )

    async def scenario() -> None:
        with pytest.raises(ValueError, match="instrument_id"):
            await load_sector_map(session)  # type: ignore[arg-type]

    asyncio.run(scenario())
