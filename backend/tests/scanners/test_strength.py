"""Strength Board formula, ranking, and read-only range loader tests."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from scanners.snapshots import SnapshotQuote
from scanners.strength import (
    DailyBar,
    average_daily_range_50d,
    build_strength_board,
    compute_strength,
    load_daily_bars_before,
)

T0 = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)


def make_quote(
    instrument: str = "NSE:RELIANCE",
    *,
    ltp: str = "104",
    prev_close: str | None = "100",
    day_open: str | None = "100",
    day_high: str | None = "105",
    day_low: str | None = "99.5",
) -> SnapshotQuote:
    return SnapshotQuote(
        instrument_id=instrument,
        ltp=Decimal(ltp),
        prev_close=Decimal(prev_close) if prev_close is not None else None,
        day_open=Decimal(day_open) if day_open is not None else None,
        day_high=Decimal(day_high) if day_high is not None else None,
        day_low=Decimal(day_low) if day_low is not None else None,
        cum_volume=1000,
        exchange_ts=T0,
    )


def make_daily_bars(
    count: int = 50,
    *,
    range_value: str = "5",
    start: date = date(2026, 10, 1),
) -> list[DailyBar]:
    high = Decimal("100") + Decimal(range_value)
    low = Decimal("100")
    return [
        DailyBar(trade_date=start + timedelta(days=i), high=high, low=low)
        for i in range(count)
    ]


def test_daily_bar_validation() -> None:
    with pytest.raises(ValueError, match="date"):
        DailyBar(
            trade_date=datetime(2026, 10, 1),  # type: ignore[arg-type]
            high=Decimal("10"),
            low=Decimal("9"),
        )
    with pytest.raises(ValueError, match="high"):
        DailyBar(
            trade_date=date(2026, 10, 1),
            high=Decimal("9"),
            low=Decimal("10"),
        )
    with pytest.raises(ValueError, match="Decimal"):
        DailyBar(
            trade_date=date(2026, 10, 1),
            high=10.0,  # type: ignore[arg-type]
            low=Decimal("9"),
        )


def test_average_daily_range_requires_lookback_and_uses_last_window() -> None:
    assert average_daily_range_50d(make_daily_bars(49)) is None
    assert average_daily_range_50d(make_daily_bars(50)) == Decimal("5.0000")

    bars = make_daily_bars(51)
    bars[0] = DailyBar(
        trade_date=bars[0].trade_date,
        high=Decimal("200"),
        low=Decimal("100"),
    )
    assert average_daily_range_50d(bars) == Decimal("5.0000")
    assert average_daily_range_50d([]) is None

    with pytest.raises(ValueError, match="lookback"):
        average_daily_range_50d(make_daily_bars(50), lookback=0)
    unordered = make_daily_bars(2)
    with pytest.raises(ValueError, match="ascending"):
        average_daily_range_50d([unordered[1], unordered[0]])
    with pytest.raises(ValueError, match="DailyBar"):
        average_daily_range_50d(["nope"])  # type: ignore[list-item]


def test_compute_strength_bullish_pass_and_zero_gate() -> None:
    passing = compute_strength(make_quote(), Decimal("5"))
    assert passing is not None
    assert passing.bias == "BULLISH"
    assert passing.dominant_move == Decimal("4")
    assert passing.opposite_move == Decimal("0.5")
    assert passing.dominance_ok is True
    assert passing.score == Decimal("0.8000")

    zeroed = compute_strength(
        make_quote(ltp="102", day_low="99"), Decimal("5")
    )
    assert zeroed is not None
    assert zeroed.bias == "BULLISH"
    assert zeroed.dominant_move == Decimal("2")
    assert zeroed.opposite_move == Decimal("1")
    assert zeroed.dominance_ok is False
    assert zeroed.score == Decimal("0.0000")


def test_compute_strength_bearish_pass_and_zero_gate() -> None:
    passing = compute_strength(
        make_quote(
            ltp="96",
            day_open="100",
            day_high="100.5",
            day_low="90",
        ),
        Decimal("5"),
    )
    assert passing is not None
    assert passing.bias == "BEARISH"
    assert passing.dominant_move == Decimal("4")
    assert passing.opposite_move == Decimal("0.5")
    assert passing.dominance_ok is True
    assert passing.score == Decimal("0.8000")

    zeroed = compute_strength(
        make_quote(
            ltp="98",
            day_open="100",
            day_high="101",
            day_low="90",
        ),
        Decimal("5"),
    )
    assert zeroed is not None
    assert zeroed.bias == "BEARISH"
    assert zeroed.dominance_ok is False
    assert zeroed.score == Decimal("0.0000")


def test_compute_strength_neutral_and_zero_opposite_side() -> None:
    neutral = compute_strength(
        make_quote(ltp="100", day_open="100"), Decimal("5")
    )
    assert neutral is not None
    assert neutral.bias == "NEUTRAL"
    assert neutral.dominant_move == Decimal("0")
    assert neutral.opposite_move == Decimal("0")
    assert neutral.dominance_ok is False
    assert neutral.score == Decimal("0.0000")

    one_sided = compute_strength(
        make_quote(ltp="104", day_open="100", day_high="104", day_low="100"),
        Decimal("5"),
    )
    assert one_sided is not None
    assert one_sided.opposite_move == Decimal("0")
    assert one_sided.dominance_ok is True
    assert one_sided.score == Decimal("0.8000")


def test_compute_strength_missing_inputs_and_validation() -> None:
    assert compute_strength(make_quote(), None) is None
    assert compute_strength(make_quote(), Decimal("0")) is None
    assert compute_strength(make_quote(day_open=None), Decimal("5")) is None
    assert compute_strength(make_quote(day_low=None), Decimal("5")) is None
    bearish_missing_high = make_quote(
        ltp="96", day_open="100", day_high=None, day_low="90"
    )
    assert compute_strength(bearish_missing_high, Decimal("5")) is None

    with pytest.raises(ValueError, match="finite Decimal"):
        compute_strength(make_quote(), Decimal("NaN"))
    with pytest.raises(ValueError, match="dominance_multiple"):
        compute_strength(make_quote(), Decimal("5"), dominance_multiple=Decimal("0"))
    with pytest.raises(ValueError, match="dominance_multiple"):
        compute_strength(
            make_quote(),
            Decimal("5"),
            dominance_multiple=2,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="SnapshotQuote"):
        compute_strength("nope", Decimal("5"))  # type: ignore[arg-type]

    relaxed = compute_strength(
        make_quote(ltp="102", day_low="99"),
        Decimal("5"),
        dominance_multiple=Decimal("1"),
    )
    assert relaxed is not None
    assert relaxed.dominance_ok is True
    assert relaxed.score == Decimal("0.4000")


def test_build_strength_board_ranks_ties_and_zeroed_rows() -> None:
    ranges = {
        "NSE:TCS": make_daily_bars(range_value="10"),
        "NSE:SBIN": make_daily_bars(range_value="5"),
        "NSE:INFY": make_daily_bars(range_value="10"),
        "NSE:WIPRO": make_daily_bars(range_value="5"),
    }
    quotes = [
        make_quote(
            "NSE:TCS", ltp="110", day_open="100", day_high="110", day_low="98"
        ),
        make_quote(
            "NSE:SBIN", ltp="105", day_open="100", day_high="105.5", day_low="98.5"
        ),
        make_quote(
            "NSE:INFY", ltp="94", day_open="100", day_high="101", day_low="90"
        ),
        make_quote(
            "NSE:WIPRO", ltp="102", day_open="100", day_high="105", day_low="99"
        ),
        make_quote("NSE:RELIANCE"),
    ]
    board = build_strength_board(quotes, ranges)
    assert [
        (row.rank, row.instrument_id, row.score) for row in board
    ] == [
        (1, "NSE:SBIN", Decimal("1.0000")),
        (2, "NSE:TCS", Decimal("1.0000")),
        (3, "NSE:INFY", Decimal("0.6000")),
        (4, "NSE:WIPRO", Decimal("0.0000")),
    ]
    assert board[3].dominance_ok is False

    with pytest.raises(ValueError, match="Duplicate"):
        build_strength_board([quotes[0], quotes[0]], ranges)
    with pytest.raises(ValueError, match="dominance_multiple"):
        build_strength_board([], {}, dominance_multiple=Decimal("-1"))
    assert build_strength_board([], {}) == ()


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


def test_load_daily_bars_before_read_only_and_ascending() -> None:
    rows = [
        SimpleNamespace(
            date=date(2026, 12, 20),
            high=Decimal("105.0000"),
            low=Decimal("100.0000"),
        ),
        SimpleNamespace(
            date=date(2026, 12, 19),
            high=Decimal("104.0000"),
            low=Decimal("99.0000"),
        ),
    ]
    session = _ReadOnlySession(rows)

    async def scenario() -> list[DailyBar]:
        return await load_daily_bars_before(
            session,  # type: ignore[arg-type]
            "NSE:RELIANCE",
            date(2026, 12, 22),
            lookback=2,
        )

    bars = asyncio.run(scenario())
    assert [bar.trade_date for bar in bars] == [
        date(2026, 12, 19),
        date(2026, 12, 20),
    ]
    sql = str(session.statements[0]).upper()
    assert "EOD_PRICES" in sql
    assert "DATE < :TRADE_DATE" in sql
    assert "ADJUSTED IS TRUE" in sql
    assert "LIMIT :LOOKBACK" in sql
    assert session.params[0] == {
        "instrument_id": "NSE:RELIANCE",
        "trade_date": date(2026, 12, 22),
        "lookback": 2,
    }

    async def unadjusted() -> list[DailyBar]:
        return await load_daily_bars_before(
            session,  # type: ignore[arg-type]
            "NSE:RELIANCE",
            date(2026, 12, 22),
            adjusted_only=False,
        )

    assert len(asyncio.run(unadjusted())) == 2
    assert "ADJUSTED IS TRUE" not in str(session.statements[1]).upper()


def test_load_daily_bars_before_validation_and_empty() -> None:
    session = _ReadOnlySession([])

    async def scenario() -> list[DailyBar]:
        with pytest.raises(ValueError, match="instrument_id"):
            await load_daily_bars_before(
                session,  # type: ignore[arg-type]
                "RELIANCE",
                date(2026, 12, 22),
            )
        with pytest.raises(ValueError, match="date"):
            await load_daily_bars_before(
                session,  # type: ignore[arg-type]
                "NSE:RELIANCE",
                datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc),
            )
        with pytest.raises(ValueError, match="lookback"):
            await load_daily_bars_before(
                session,  # type: ignore[arg-type]
                "NSE:RELIANCE",
                date(2026, 12, 22),
                lookback=0,
            )
        return await load_daily_bars_before(
            session,  # type: ignore[arg-type]
            "NSE:RELIANCE",
            date(2026, 12, 22),
        )

    assert asyncio.run(scenario()) == []
