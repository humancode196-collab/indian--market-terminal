"""Closed-bar validation and read-only 5-minute loader tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from scanners.bars import (
    ClosedBar,
    UnclosedBarError,
    load_closed_5m_bars,
    prepare_closed_bars,
)

BASE = datetime(2026, 12, 22, 3, 45, tzinfo=timezone.utc)


def make_bar(
    minutes: int = 0,
    *,
    instrument: str = "NSE:RELIANCE",
    open_: str = "100",
    high: str = "101",
    low: str = "99",
    close: str = "100.5",
    volume: int = 10,
    interval: int = 5,
) -> ClosedBar:
    return ClosedBar(
        instrument_id=instrument,
        time=BASE + timedelta(minutes=minutes),
        open=Decimal(open_),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=volume,
        interval_minutes=interval,
    )


def test_closed_bar_normalizes_utc_and_checks_bucket_close() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    bar = ClosedBar(
        instrument_id="NSE:RELIANCE",
        time=datetime(2026, 12, 22, 9, 15, tzinfo=ist),
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
    )
    assert bar.time == BASE
    assert bar.close_time == BASE + timedelta(minutes=5)
    assert bar.is_closed_at(bar.close_time) is True
    assert bar.is_closed_at(bar.close_time - timedelta(seconds=1)) is False
    with pytest.raises(ValueError, match="timezone-aware"):
        bar.is_closed_at(datetime(2026, 12, 22, 4, 0))


def test_closed_bar_validation() -> None:
    with pytest.raises(ValueError, match="high"):
        make_bar(high="100.2", close="100.5")
    with pytest.raises(ValueError, match="low"):
        make_bar(low="100.1", open_="100")
    with pytest.raises(ValueError, match="Decimal"):
        ClosedBar(
            instrument_id="NSE:RELIANCE",
            time=BASE,
            open=100.0,  # type: ignore[arg-type]
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        )
    with pytest.raises(ValueError, match="positive"):
        make_bar(open_="0")
    with pytest.raises(ValueError, match="timezone-aware"):
        ClosedBar(
            instrument_id="NSE:RELIANCE",
            time=datetime(2026, 12, 22, 3, 45),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        )
    with pytest.raises(ValueError, match="instrument_id"):
        make_bar(instrument="reliance")
    with pytest.raises(ValueError, match="volume"):
        make_bar(volume=-1)
    with pytest.raises(ValueError, match="volume"):
        make_bar(volume=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="interval_minutes"):
        make_bar(interval=0)
    with pytest.raises(ValueError, match="interval_minutes"):
        make_bar(interval=True)  # type: ignore[arg-type]


def test_prepare_closed_bars_rejects_bad_sequences() -> None:
    as_of = BASE + timedelta(minutes=15)
    first = make_bar(0)
    second = make_bar(5)
    with pytest.raises(ValueError, match="At least one"):
        prepare_closed_bars([], as_of=as_of)
    assert prepare_closed_bars([], as_of=as_of, allow_empty=True) == ()
    with pytest.raises(ValueError, match="ascending"):
        prepare_closed_bars([first, first], as_of=as_of)
    with pytest.raises(ValueError, match="ascending"):
        prepare_closed_bars([second, first], as_of=as_of)
    other = make_bar(5, instrument="NSE:TCS")
    with pytest.raises(ValueError, match="one instrument"):
        prepare_closed_bars([first, other], as_of=as_of)
    with pytest.raises(ValueError, match="interval_minutes"):
        prepare_closed_bars([second], as_of=as_of, interval_minutes=15)
    with pytest.raises(ValueError, match="Only ClosedBar"):
        prepare_closed_bars(["nope"], as_of=as_of)  # type: ignore[list-item]
    assert prepare_closed_bars([first, second], as_of=as_of) == (first, second)


def test_prepare_closed_bars_rejects_unclosed_bar() -> None:
    bar = make_bar(0)
    with pytest.raises(UnclosedBarError, match="not closed"):
        prepare_closed_bars(
            [bar], as_of=bar.close_time - timedelta(seconds=1)
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        prepare_closed_bars([bar], as_of=datetime(2026, 12, 22, 4, 0))


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows


class _ReadOnlySession:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows
        self.statements: list[Any] = []
        self.params: list[Any] = []

    async def execute(self, statement: Any, params: Any = None) -> _FakeResult:
        sql = str(statement).upper()
        for keyword in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE"):
            assert keyword not in sql
        self.statements.append(statement)
        self.params.append(params)
        return _FakeResult(self._rows)


def test_load_closed_5m_bars_read_only() -> None:
    rows = [
        SimpleNamespace(
            instrument_id="NSE:RELIANCE",
            time=BASE,
            open=Decimal("100.0000"),
            high=Decimal("101.0000"),
            low=Decimal("99.0000"),
            close=Decimal("100.5000"),
            volume=10,
        ),
        SimpleNamespace(
            instrument_id="NSE:RELIANCE",
            time=BASE + timedelta(minutes=5),
            open=Decimal("100.5000"),
            high=Decimal("102.0000"),
            low=Decimal("100.0000"),
            close=Decimal("101.5000"),
            volume=20,
        ),
    ]
    session = _ReadOnlySession(rows)
    ist = timezone(timedelta(hours=5, minutes=30))
    as_of = BASE + timedelta(minutes=10)

    async def scenario() -> list[ClosedBar]:
        return await load_closed_5m_bars(
            session,  # type: ignore[arg-type]
            "NSE:RELIANCE",
            datetime(2026, 12, 22, 9, 15, tzinfo=ist),
            BASE + timedelta(hours=1),
            as_of=as_of,
        )

    bars = asyncio.run(scenario())
    assert [bar.close for bar in bars] == [Decimal("100.5000"), Decimal("101.5000")]
    assert [bar.time for bar in bars] == [BASE, BASE + timedelta(minutes=5)]
    sql = str(session.statements[0]).upper()
    assert "CANDLES_5M" in sql
    assert "INTERVAL '5 MINUTES' <= :AS_OF" in sql
    assert session.params[0] == {
        "instrument_id": "NSE:RELIANCE",
        "start": BASE,
        "end": BASE + timedelta(hours=1),
        "as_of": as_of,
    }


def test_load_closed_5m_bars_rejects_unclosed_row_and_bad_args() -> None:
    as_of = BASE + timedelta(minutes=5)
    unclosed = SimpleNamespace(
        instrument_id="NSE:RELIANCE",
        time=BASE + timedelta(minutes=5),
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=1,
    )
    session = _ReadOnlySession([unclosed])

    async def scenario() -> None:
        with pytest.raises(UnclosedBarError, match="not closed"):
            await load_closed_5m_bars(
                session,  # type: ignore[arg-type]
                "NSE:RELIANCE",
                BASE,
                as_of,
                as_of=as_of,
            )
        with pytest.raises(ValueError, match="instrument_id"):
            await load_closed_5m_bars(
                session,  # type: ignore[arg-type]
                "RELIANCE",
                BASE,
                as_of,
                as_of=as_of,
            )
        with pytest.raises(ValueError, match="timezone-aware"):
            await load_closed_5m_bars(
                session,  # type: ignore[arg-type]
                "NSE:RELIANCE",
                datetime(2026, 12, 22, 4, 0),
                as_of,
                as_of=as_of,
            )
        with pytest.raises(ValueError, match="on or before"):
            await load_closed_5m_bars(
                session,  # type: ignore[arg-type]
                "NSE:RELIANCE",
                as_of,
                BASE,
                as_of=as_of,
            )

    asyncio.run(scenario())


def test_load_closed_5m_bars_empty_result() -> None:
    session = _ReadOnlySession([])

    async def scenario() -> list[ClosedBar]:
        return await load_closed_5m_bars(
            session,  # type: ignore[arg-type]
            "NSE:RELIANCE",
            BASE,
            BASE + timedelta(hours=1),
            as_of=BASE + timedelta(hours=2),
        )

    assert asyncio.run(scenario()) == []
