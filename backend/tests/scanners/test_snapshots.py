"""Snapshot decoding and read-only ``snap:*`` loader tests."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from scanners.snapshots import (
    SnapshotError,
    SnapshotQuote,
    load_snapshots,
    parse_snapshot_quote,
    parse_snapshots,
)

T0 = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
IST = timezone(timedelta(hours=5, minutes=30))


def payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "instrument_id": "NSE:RELIANCE",
        "ltp": "2500.50",
        "prev_close": "2480.00",
        "day_open": "2485.00",
        "day_high": "2510.00",
        "day_low": "2475.00",
        "cum_volume": 1000,
        "exchange_ts": "2026-12-22T04:00:00+00:00",
        "received_ts": "2026-12-22T04:00:01+00:00",
    }
    base.update(overrides)
    return base


def test_parse_snapshot_quote_from_json_and_bytes() -> None:
    raw = payload(
        ltp=2500.5,
        prev_close=2480,
        day_high=2510.0,
        exchange_ts="2026-12-22T09:30:00+05:30",
        received_ts=None,
    )
    quote = parse_snapshot_quote(json.dumps(raw).encode("utf-8"))
    assert quote.instrument_id == "NSE:RELIANCE"
    assert quote.ltp == Decimal("2500.5")
    assert isinstance(quote.ltp, Decimal)
    assert quote.prev_close == Decimal("2480")
    assert quote.day_high == Decimal("2510.0")
    assert quote.cum_volume == 1000
    assert quote.exchange_ts == T0
    assert quote.received_ts is None

    direct = parse_snapshot_quote(payload(cum_volume="1500"))
    assert direct.cum_volume == 1500


def test_parse_snapshot_quote_optional_fields() -> None:
    raw = payload(
        prev_close=None,
        day_open=None,
        day_high=None,
        day_low=None,
        cum_volume=None,
    )
    del raw["received_ts"]
    quote = parse_snapshot_quote(raw)
    assert quote.prev_close is None
    assert quote.day_open is None
    assert quote.day_high is None
    assert quote.day_low is None
    assert quote.cum_volume is None
    assert quote.received_ts is None


def test_parse_snapshot_quote_rejects_bad_payloads() -> None:
    with pytest.raises(SnapshotError, match="valid JSON"):
        parse_snapshot_quote("{")
    with pytest.raises(SnapshotError, match="object"):
        parse_snapshot_quote("[1, 2]")
    with pytest.raises(SnapshotError, match="instrument_id"):
        parse_snapshot_quote(payload(instrument_id=None))
    with pytest.raises(SnapshotError, match="not float/bool"):
        parse_snapshot_quote(payload(ltp=2500.5))
    with pytest.raises(SnapshotError, match="not float/bool"):
        parse_snapshot_quote(payload(ltp=True))
    with pytest.raises(SnapshotError, match="ltp"):
        parse_snapshot_quote(payload(ltp="-1"))
    with pytest.raises(SnapshotError, match="prev_close"):
        parse_snapshot_quote(payload(prev_close="0"))
    with pytest.raises(SnapshotError, match="day_high"):
        parse_snapshot_quote(payload(day_high="2480"))
    with pytest.raises(SnapshotError, match="day_low"):
        parse_snapshot_quote(payload(day_low="2490"))
    with pytest.raises(SnapshotError, match="ltp must be <= day_high"):
        parse_snapshot_quote(payload(ltp="2520"))
    with pytest.raises(SnapshotError, match="ltp must be >= day_low"):
        parse_snapshot_quote(payload(ltp="2470"))
    with pytest.raises(SnapshotError, match="timezone-aware"):
        parse_snapshot_quote(payload(exchange_ts="2026-12-22T04:00:00"))
    with pytest.raises(SnapshotError, match="cum_volume"):
        parse_snapshot_quote(payload(cum_volume="abc"))
    with pytest.raises(SnapshotError, match="cum_volume"):
        parse_snapshot_quote(payload(cum_volume=True))
    with pytest.raises(SnapshotError, match="ltp"):
        parse_snapshot_quote(payload(ltp="NaN"))


def test_snapshot_quote_direct_validation() -> None:
    with pytest.raises(SnapshotError, match="Decimal"):
        SnapshotQuote(
            instrument_id="NSE:RELIANCE",
            ltp=100.0,  # type: ignore[arg-type]
            prev_close=None,
            day_open=None,
            day_high=None,
            day_low=None,
            cum_volume=None,
            exchange_ts=T0,
        )
    with pytest.raises(SnapshotError, match="timezone-aware"):
        SnapshotQuote(
            instrument_id="NSE:RELIANCE",
            ltp=Decimal("100"),
            prev_close=None,
            day_open=None,
            day_high=None,
            day_low=None,
            cum_volume=None,
            exchange_ts=datetime(2026, 12, 22, 4, 0),
        )
    with pytest.raises(SnapshotError, match="exchange_ts"):
        SnapshotQuote(
            instrument_id="NSE:RELIANCE",
            ltp=Decimal("100"),
            prev_close=None,
            day_open=None,
            day_high=None,
            day_low=None,
            cum_volume=None,
            exchange_ts="2026-12-22T04:00:00Z",  # type: ignore[arg-type]
        )
    quote = SnapshotQuote(
        instrument_id="NSE:M&M",
        ltp=Decimal("100"),
        prev_close=None,
        day_open=None,
        day_high=None,
        day_low=None,
        cum_volume=0,
        exchange_ts=datetime(2026, 12, 22, 9, 30, tzinfo=IST),
    )
    assert quote.exchange_ts == T0


def test_parse_snapshots_sorted_and_unique() -> None:
    quotes = parse_snapshots(
        {
            "snap:NSE:TCS": payload(instrument_id="NSE:TCS"),
            "snap:NSE:RELIANCE": payload(),
        }
    )
    assert [quote.instrument_id for quote in quotes] == [
        "NSE:RELIANCE",
        "NSE:TCS",
    ]
    with pytest.raises(SnapshotError, match="Duplicate"):
        parse_snapshots(
            {
                "snap:a": payload(),
                "snap:b": payload(),
            }
        )


class _FakeRedis:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.hget_calls: list[tuple[str, str]] = []

    async def scan_iter(self, match: str) -> Any:
        assert match == "snap:*"
        for key in reversed(list(self.data)):
            yield key

    async def hget(self, key: str, field: str) -> Any:
        assert field == "quote"
        self.hget_calls.append((key, field))
        return self.data.get(key)


def test_load_snapshots_read_only_scan_and_hget() -> None:
    client = _FakeRedis(
        {
            "snap:NSE:TCS": json.dumps(payload(instrument_id="NSE:TCS")),
            "snap:NSE:RELIANCE": json.dumps(payload()).encode("utf-8"),
        }
    )

    async def scenario() -> tuple[SnapshotQuote, ...]:
        return await load_snapshots(client)

    quotes = asyncio.run(scenario())
    assert [quote.instrument_id for quote in quotes] == [
        "NSE:RELIANCE",
        "NSE:TCS",
    ]
    assert client.hget_calls == [
        ("snap:NSE:RELIANCE", "quote"),
        ("snap:NSE:TCS", "quote"),
    ]


def test_load_snapshots_rejects_missing_or_bad_values() -> None:
    async def scenario() -> None:
        with pytest.raises(SnapshotError, match="missing its quote field"):
            await load_snapshots(_FakeRedis({"snap:NSE:TCS": None}))
        with pytest.raises(SnapshotError, match="not text"):
            await load_snapshots(_FakeRedis({"snap:NSE:TCS": 123}))
        with pytest.raises(SnapshotError, match="UTF-8"):
            await load_snapshots(_FakeRedis({"snap:NSE:TCS": b"\xff\xfe"}))

    asyncio.run(scenario())
    assert not hasattr(_FakeRedis({}), "hset")
    assert not hasattr(_FakeRedis({}), "publish")
