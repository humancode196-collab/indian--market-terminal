"""TimescaleDB #10296 guard: 5m/15m/1d caggs match raw candles_1m across chunks."""

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    MetaData,
    Numeric,
    Table,
    Text,
    delete,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.contracts.market import Candle
from app.db.engine import AsyncSessionLocal, engine
from app.db.models import Candle1m

IST = ZoneInfo("Asia/Kolkata")
INSTRUMENT = "NSE:CAGGT"

PAST_DAYS = [
    datetime(2026, 11, 24, 9, 15, tzinfo=IST),
    datetime(2026, 11, 26, 9, 15, tzinfo=IST),
    datetime(2026, 11, 30, 9, 15, tzinfo=IST),
    datetime(2026, 12, 2, 9, 15, tzinfo=IST),
    datetime(2026, 12, 4, 9, 15, tzinfo=IST),
    datetime(2026, 12, 8, 9, 15, tzinfo=IST),
]
MINUTES_PER_DAY = 45
CHUNK_SPAN_DAYS = 2

# (view, bucket size in minutes; None means one IST calendar-day bucket)
VIEWS: list[tuple[str, int | None]] = [
    ("candles_5m", 5),
    ("candles_15m", 15),
    ("candles_1d", None),
]


def _row(start: datetime, offset_minutes: int, seed: int) -> dict[str, Any]:
    time = start + timedelta(minutes=offset_minutes)
    open_ = Decimal("1000.00") + Decimal(seed) * Decimal("0.25")
    close = open_ + Decimal("1.50")
    high = close + Decimal("0.75")
    low = open_ - Decimal("0.50")
    volume = 1000 + offset_minutes * 13 + seed
    # Validate with the contract (Decimal prices, instrument id format).
    Candle(
        instrument_id=INSTRUMENT,
        time=time,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
    )
    return {
        "instrument_id": INSTRUMENT,
        "time": time,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def _table(name: str, schema: str | None = None) -> Table:
    """Build a trusted Table object (names come from constants/catalog only)."""
    return Table(
        name,
        MetaData(),
        Column("instrument_id", Text),
        Column("time", DateTime(timezone=True)),
        Column("open", Numeric(18, 4)),
        Column("high", Numeric(18, 4)),
        Column("low", Numeric(18, 4)),
        Column("close", Numeric(18, 4)),
        Column("volume", BigInteger),
        schema=schema,
    )


def _bucket_start(time: datetime, bucket_minutes: int | None) -> datetime:
    local = time.astimezone(IST)
    if bucket_minutes is None:
        return local.replace(hour=0, minute=0, second=0, microsecond=0)
    return local.replace(
        minute=(local.minute // bucket_minutes) * bucket_minutes,
        second=0,
        microsecond=0,
    )


def _aggregate(
    rows: list[tuple[Any, ...]], bucket_minutes: int | None
) -> list[tuple[Any, ...]]:
    """Aggregate ordered raw 1m rows into OHLCV buckets in Python."""
    buckets: dict[datetime, list[Any]] = {}
    for time, open_, high, low, close, volume in rows:
        key = _bucket_start(time, bucket_minutes)
        agg = buckets.get(key)
        if agg is None:
            buckets[key] = [key, open_, high, low, close, volume]
        else:
            agg[2] = max(agg[2], high)
            agg[3] = min(agg[3], low)
            agg[4] = close
            agg[5] += volume
    return [tuple(buckets[key]) for key in sorted(buckets)]


async def _delete_raw() -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            delete(Candle1m).where(Candle1m.instrument_id == INSTRUMENT)
        )
        await session.commit()


async def _refresh(start: datetime, end: datetime) -> None:
    """Refresh caggs in hierarchy order (requires an autocommit connection)."""
    async with engine.connect() as conn:
        autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
        for view, _bucket in VIEWS:
            await autocommit.execute(
                text(
                    "CALL refresh_continuous_aggregate("
                    f"'{view}', CAST(:start AS TIMESTAMPTZ), "
                    "CAST(:end AS TIMESTAMPTZ), force => true)"
                ),
                {"start": start, "end": end},
            )


async def _assert_matches(
    raw_range: tuple[datetime, datetime],
    view_range: tuple[datetime, datetime],
    spec: tuple[str, int | None],
) -> int:
    raw_start, raw_end = raw_range
    view_start, view_end = view_range
    view, bucket_minutes = spec
    columns = (
        Candle1m.time,
        Candle1m.open,
        Candle1m.high,
        Candle1m.low,
        Candle1m.close,
        Candle1m.volume,
    )
    view_table = _table(view)
    view_columns = (
        view_table.c.time,
        view_table.c.open,
        view_table.c.high,
        view_table.c.low,
        view_table.c.close,
        view_table.c.volume,
    )
    async with AsyncSessionLocal() as session:
        raw_result = await session.execute(
            select(*columns)
            .where(
                Candle1m.instrument_id == INSTRUMENT,
                Candle1m.time >= raw_start,
                Candle1m.time < raw_end,
            )
            .order_by(Candle1m.time)
        )
        raw_rows = [tuple(row) for row in raw_result.fetchall()]
        view_result = await session.execute(
            select(*view_columns)
            .where(
                view_table.c.instrument_id == INSTRUMENT,
                view_table.c.time >= view_start,
                view_table.c.time < view_end,
            )
            .order_by(view_table.c.time)
        )
        view_rows = [
            (time.astimezone(IST), open_, high, low, close, volume)
            for time, open_, high, low, close, volume in view_result.fetchall()
        ]
    aggregated = _aggregate(raw_rows, bucket_minutes)
    assert view_rows == aggregated, (
        f"{view} mismatch:\nview={view_rows}\nraw={aggregated}"
    )
    return len(aggregated)


async def _materialized_count(
    view: str, start: datetime, end: datetime
) -> int:
    async with AsyncSessionLocal() as session:
        names = await session.execute(
            text(
                "SELECT materialization_hypertable_schema, "
                "materialization_hypertable_name "
                "FROM timescaledb_information.continuous_aggregates "
                "WHERE view_name = :view"
            ),
            {"view": view},
        )
        schema, table_name = names.one()
        mat_table = _table(str(table_name), str(schema))
        count_result = await session.execute(
            select(text("count(*)"))
            .select_from(mat_table)
            .where(
                mat_table.c.instrument_id == INSTRUMENT,
                mat_table.c.time >= start,
                mat_table.c.time < end,
            )
        )
        count = count_result.scalar_one()
    return int(count)


async def _scenario() -> None:
    past_start = min(PAST_DAYS)
    past_end = max(PAST_DAYS) + timedelta(hours=2)
    # Refresh window aligned to IST day boundaries (required for 1d refresh)
    # and covering only past days, so today's fresh rows stay real-time.
    refresh_start = past_start.replace(hour=0, minute=0, second=0, microsecond=0)
    refresh_end = (
        max(PAST_DAYS).replace(hour=0, minute=0, second=0, microsecond=0)
        + timedelta(days=1)
    )

    # Fresh bars sit in the current 5m bucket: its end is in the future, which
    # is always newer than (now - end_offset), so it stays real-time only.
    now = datetime.now(IST).replace(second=0, microsecond=0)
    fresh_start = now - timedelta(minutes=now.minute % 5)
    fresh_end = fresh_start + timedelta(minutes=5)
    fresh_day_start = fresh_start.replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    fresh_day_end = fresh_day_start + timedelta(days=1)
    fresh_rows = [
        _row(fresh_start, 0, 9000),
        _row(fresh_start, 1, 9001),
    ]

    past_rows = [
        _row(day_start, i, day_index * 100 + i)
        for day_index, day_start in enumerate(PAST_DAYS)
        for i in range(MINUTES_PER_DAY)
    ]

    await _delete_raw()
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(pg_insert(Candle1m), past_rows + fresh_rows)
            await session.commit()
            # Verify the data really spans multiple 7-day chunks (#10296).
            chunk_count = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM timescaledb_information.chunks "
                        "WHERE hypertable_name = 'candles_1m' "
                        "AND range_end > :start AND range_start < :end"
                    ),
                    {"start": past_start, "end": past_end},
                )
            ).scalar_one()
            assert chunk_count >= CHUNK_SPAN_DAYS

        # Materialize the past range; leave fresh rows unmaterialized.
        await _refresh(refresh_start, refresh_end)

        past_range = (past_start, past_end)
        view_past_range = (refresh_start, refresh_end)
        for spec in VIEWS:
            assert await _assert_matches(past_range, view_past_range, spec) > 0

        # Real-time path (inside end_offset, not refreshed). Day-bucket views
        # return the bucket start, so query from IST midnight.
        fresh_range = (fresh_start, fresh_end)
        view_fresh_range = (fresh_day_start, fresh_day_end)
        for spec in VIEWS:
            assert await _assert_matches(fresh_range, view_fresh_range, spec) > 0

        # Materialized-only view has past rows but none for fresh range.
        view_name, _bucket = VIEWS[0]
        assert await _materialized_count(view_name, past_start, past_end) > 0
        assert await _materialized_count(view_name, fresh_start, fresh_end) == 0
    finally:
        await _delete_raw()
        # Recompute the past cagg range after deleting raw test rows so no
        # stale materialized rows remain for the test instrument. The fresh
        # range was never materialized, so real-time reads follow raw rows.
        await _refresh(refresh_start, refresh_end)


async def _run() -> None:
    try:
        await _scenario()
    finally:
        await engine.dispose()


def test_caggs_match_raw_across_chunk_boundaries():
    asyncio.run(_run())
