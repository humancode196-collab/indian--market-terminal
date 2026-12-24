"""Bar validation, fixture loaders, and read-only DB loader tests."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backtest.data import (
    Bar,
    bars_from_rows,
    load_bars_csv,
    load_bars_json,
    load_eod_bars,
    load_intraday_bars,
    prepare_bars,
)

IST_OFFSET_TEST_UTC = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)


def make_bar(
    hour: int = 4,
    *,
    instrument_id: str = "NSE:RELIANCE",
    open_: str = "100.00",
    high: str = "105.00",
    low: str = "99.00",
    close: str = "104.00",
    volume: int = 1000,
) -> Bar:
    return Bar(
        instrument_id=instrument_id,
        time=datetime(2026, 12, 22, hour, 0, tzinfo=timezone.utc),
        open=Decimal(open_),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=volume,
    )


def test_bar_normalizes_time_to_utc_and_validates_bounds() -> None:
    bar = make_bar()
    assert bar.time == IST_OFFSET_TEST_UTC
    with pytest.raises(ValueError, match="bracket"):
        make_bar(high="101.00", close="104.00")
    with pytest.raises(ValueError, match="bracket"):
        make_bar(low="102.00", open_="100.00")
    with pytest.raises(ValueError, match="Decimal"):
        Bar(
            instrument_id="NSE:RELIANCE",
            time=IST_OFFSET_TEST_UTC,
            open=100.0,  # type: ignore[arg-type]
            high=Decimal("105"),
            low=Decimal("99"),
            close=Decimal("104"),
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        Bar(
            instrument_id="NSE:RELIANCE",
            time=datetime(2026, 12, 22, 4, 0),
            open=Decimal("100"),
            high=Decimal("105"),
            low=Decimal("99"),
            close=Decimal("104"),
        )
    with pytest.raises(ValueError, match="instrument_id"):
        make_bar(instrument_id="reliance")
    with pytest.raises(ValueError, match="volume"):
        make_bar(volume=-1)


def test_prepare_bars_rejects_empty_mixed_and_unordered() -> None:
    with pytest.raises(ValueError, match="At least one"):
        prepare_bars([])
    first = make_bar(4)
    duplicate = make_bar(4)
    with pytest.raises(ValueError, match="ascending"):
        prepare_bars([first, duplicate])
    later = make_bar(5)
    with pytest.raises(ValueError, match="ascending"):
        prepare_bars([later, first])
    other = make_bar(5, instrument_id="NSE:TCS")
    with pytest.raises(ValueError, match="one instrument"):
        prepare_bars([first, other])
    with pytest.raises(ValueError, match="Bar instances"):
        prepare_bars(["not-a-bar"])  # type: ignore[list-item]


def test_load_bars_csv_and_json(tmp_path: Path) -> None:
    csv_path = tmp_path / "bars.csv"
    csv_path.write_text(
        "instrument_id,time,open,high,low,close,volume\n"
        "NSE:RELIANCE,2026-12-22T10:00:00+00:00,100,105,99,104,1000\n"
        "NSE:RELIANCE,2026-12-23T10:00:00+00:00,104,108,103,107,1200\n",
        encoding="utf-8",
    )
    csv_bars = load_bars_csv(csv_path)
    assert [bar.close for bar in csv_bars] == [Decimal("104"), Decimal("107")]
    assert csv_bars[0].time == datetime(2026, 12, 22, 10, tzinfo=timezone.utc)

    no_instrument = tmp_path / "no_inst.csv"
    no_instrument.write_text(
        "time,open,high,low,close,volume\n"
        "2026-12-22T10:00:00Z,100,105,99,104,1000\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="instrument_id"):
        load_bars_csv(no_instrument)
    parsed = load_bars_csv(no_instrument, instrument_id="NSE:TCS")
    assert parsed[0].instrument_id == "NSE:TCS"

    json_path = tmp_path / "bars.json"
    json_path.write_text(
        '{"bars": [{"instrument_id": "NSE:RELIANCE", '
        '"time": "2026-12-22T10:00:00Z", "open": 100.25, '
        '"high": 105.5, "low": 99.75, "close": 104.5, "volume": 50}]}',
        encoding="utf-8",
    )
    json_bars = load_bars_json(json_path)
    assert json_bars[0].open == Decimal("100.25")
    assert isinstance(json_bars[0].open, Decimal)

    bad_json = tmp_path / "bad.json"
    bad_json.write_text('{"bars": "nope"}', encoding="utf-8")
    with pytest.raises(ValueError, match="list"):
        load_bars_json(bad_json)
    bad_row = tmp_path / "bad_row.json"
    bad_row.write_text('[1, 2]', encoding="utf-8")
    with pytest.raises(ValueError, match="object"):
        load_bars_json(bad_row)

    rows = [
        {
            "instrument_id": "NSE:RELIANCE",
            "time": "2026-12-22T10:00:00Z",
            "open": "100",
            "high": "105",
            "low": "99",
            "close": "104",
        }
    ]
    assert bars_from_rows(rows)[0].volume == 0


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


def test_load_eod_bars_read_only() -> None:
    rows = [
        SimpleNamespace(
            instrument_id="NSE:RELIANCE",
            date=date(2026, 12, 22),
            open=Decimal("100.0000"),
            high=Decimal("105.0000"),
            low=Decimal("99.0000"),
            close=Decimal("104.0000"),
            volume=1000,
        ),
        SimpleNamespace(
            instrument_id="NSE:RELIANCE",
            date=date(2026, 12, 23),
            open=Decimal("104.0000"),
            high=Decimal("108.0000"),
            low=Decimal("103.0000"),
            close=Decimal("107.0000"),
            volume=1200,
        ),
    ]
    session = _ReadOnlySession(rows)

    async def scenario() -> list[Bar]:
        return await load_eod_bars(
            session,  # type: ignore[arg-type]
            "NSE:RELIANCE",
            date(2026, 12, 22),
            date(2026, 12, 23),
        )

    bars = asyncio.run(scenario())
    assert [bar.close for bar in bars] == [Decimal("104.0000"), Decimal("107.0000")]
    assert bars[0].time == datetime(2026, 12, 22, 10, tzinfo=timezone.utc)
    assert "adjusted" in str(session.statements[0])


def test_load_eod_bars_rejects_bad_range_and_empty_is_ok() -> None:
    session = _ReadOnlySession([])

    async def scenario() -> None:
        with pytest.raises(ValueError, match="on or before"):
            await load_eod_bars(
                session,  # type: ignore[arg-type]
                "NSE:RELIANCE",
                date(2026, 12, 23),
                date(2026, 12, 22),
            )
        bars = await load_eod_bars(
            session,  # type: ignore[arg-type]
            "NSE:RELIANCE",
            date(2026, 12, 22),
            date(2026, 12, 23),
            adjusted_only=False,
        )
        assert bars == []

    asyncio.run(scenario())


def test_load_intraday_bars_read_only() -> None:
    rows = [
        SimpleNamespace(
            instrument_id="NSE:RELIANCE",
            time=datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc),
            open=Decimal("100.0000"),
            high=Decimal("105.0000"),
            low=Decimal("99.0000"),
            close=Decimal("104.0000"),
            volume=1000,
        )
    ]
    session = _ReadOnlySession(rows)
    start = datetime(2026, 12, 22, 3, 45, tzinfo=timezone.utc)
    end = datetime(2026, 12, 22, 4, 15, tzinfo=timezone.utc)

    async def scenario() -> list[Bar]:
        return await load_intraday_bars(
            session,  # type: ignore[arg-type]
            "NSE:RELIANCE",
            start,
            end,
        )

    bars = asyncio.run(scenario())
    assert len(bars) == 1
    assert "candles_5m" in str(session.statements[0])
    assert session.params[0] == {
        "instrument_id": "NSE:RELIANCE",
        "start": start,
        "end": end,
    }

    async def bad_range() -> None:
        with pytest.raises(ValueError, match="timezone-aware"):
            await load_intraday_bars(
                session,  # type: ignore[arg-type]
                "NSE:RELIANCE",
                datetime(2026, 12, 22, 4, 0),
                end,
            )
        with pytest.raises(ValueError, match="on or before"):
            await load_intraday_bars(
                session,  # type: ignore[arg-type]
                "NSE:RELIANCE",
                end,
                start,
            )

    asyncio.run(bad_range())
