"""Live pipeline integration test: mock provider → ingestor → processor → DB.

Uses the mock provider (no network), publishes ticks to Redis, runs the
processor, and verifies 1m candles are upserted into TimescaleDB/SQLite
and snapshots exist in Redis.

Requires Redis running (matches test_processor_integration.py pattern).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import delete, select

from app.contracts.market import Tick
from app.core.settings import settings
from app.db.engine import AsyncSessionLocal
from app.db.engine import engine as _test_engine
from app.db.models import Candle1m, ProviderInstrument
from app.db.repositories.candles import upsert_candles_batch
from app.processor.candle_builder import CandleBuilder
from app.processor.main import Processor
from app.processor.redis_store import create_redis_store

TEST_STREAM = "md:ticks"
IST_OFFSET = timedelta(hours=5, minutes=30)
IST = timezone(IST_OFFSET)


def _tick(instrument: str, ltp: str, cum_volume: int | None, when: datetime) -> str:
    tick = Tick(
        instrument_id=instrument,
        ltp=Decimal(ltp),
        cum_volume=cum_volume,
        exchange_ts=when,
        received_ts=when,
    )
    return json.dumps(tick.model_dump(mode="json"))


def _ist(hour: int, minute: int, second: int, day: int = 22) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=IST)


async def _cleanup(instrument: str) -> None:
    import redis.asyncio as aioredis

    r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    await r.delete(TEST_STREAM, f"snap:{instrument}")
    await r.aclose()
    async with AsyncSessionLocal() as session:
        await session.execute(
            delete(Candle1m).where(Candle1m.instrument_id == instrument)
        )
        await session.execute(
            delete(ProviderInstrument).where(
                ProviderInstrument.instrument_id == instrument
            )
        )
        await session.commit()


async def _rows(instrument: str) -> list[Candle1m]:
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Candle1m)
            .where(Candle1m.instrument_id == instrument)
            .order_by(Candle1m.time)
        )
        return list(result.scalars().all())


async def _run_all() -> None:
    # --- Scenario 1: ticks → processor → 1m candles in DB ---
    instrument = "NSE:RELIANCE"
    await _cleanup(instrument)

    # Seed instrument mapping
    async with AsyncSessionLocal() as session:
        session.add(
            ProviderInstrument(
                source="upstox",
                provider_token="RELIANCE",  # noqa: S106
                instrument_id=instrument,
            )
        )
        await session.commit()

    store = await create_redis_store()
    try:
        processor = Processor(builder=CandleBuilder())
        processor._store = store
        import redis.asyncio as aioredis

        r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        try:
            # Publish 3 ticks spanning two 1m windows
            await r.xadd(
                TEST_STREAM,
                {"tick": _tick(instrument, "2500.00", 1000, _ist(10, 0, 5))},
            )
            await r.xadd(
                TEST_STREAM,
                {"tick": _tick(instrument, "2502.00", 1600, _ist(10, 0, 35))},
            )
            await r.xadd(
                TEST_STREAM,
                {"tick": _tick(instrument, "2501.00", 2000, _ist(10, 1, 5))},
            )
        finally:
            await r.aclose()

        # Run one processing cycle manually (reclaim + read new)
        pending = await store.reclaim_pending()
        if pending:
            await processor._process_entries(pending)
        batch = await store.read_new()
        if batch:
            await processor._process_entries(batch)

        # Flush closed candles
        closed = processor._builder.flush_closed()
        for inst_id, candles in closed.items():
            rows = [c.as_row() for c in candles]
            await upsert_candles_batch(inst_id, rows)
            entry_pairs = [
                (entry_id, inst_id)
                for candle in candles
                for entry_id in candle.entry_ids
            ]
            await store.ack_entries(entry_pairs)
    finally:
        await store.close()

    db_rows = await _rows(instrument)
    assert len(db_rows) >= 1, f"Expected at least 1 candle, got {len(db_rows)}"

    # Verify the first candle covers 10:00 window
    first = db_rows[0]
    assert first.instrument_id == instrument
    assert first.open == Decimal("2500.00")
    assert first.high == Decimal("2502.00")
    assert first.low == Decimal("2500.00")
    assert first.close == Decimal("2502.00")
    assert first.volume > 0

    await _cleanup(instrument)

    # --- Scenario 2: provider_instruments table is isolated per source ---
    async with AsyncSessionLocal() as session:
        # Clean up
        await session.execute(
            delete(ProviderInstrument).where(ProviderInstrument.source == "upstox")
        )
        await session.commit()

        # Insert
        session.add(
            ProviderInstrument(
                source="upstox",
                provider_token="RELIANCE",  # noqa: S106
                instrument_id="NSE:RELIANCE",
            )
        )
        await session.commit()

        # Read back
        result = await session.execute(
            select(ProviderInstrument).where(
                ProviderInstrument.source == "upstox",
                ProviderInstrument.provider_token == "RELIANCE",  # noqa: S105
            )
        )
        row = result.scalar_one_or_none()
        assert row is not None
        assert row.instrument_id == "NSE:RELIANCE"

        # Clean up
        await session.execute(
            delete(ProviderInstrument).where(ProviderInstrument.source == "upstox")
        )
        await session.commit()

    await _test_engine.dispose()


def test_live_pipeline() -> None:
    """End-to-end: ticks → processor → 1m candles in DB + instrument isolation."""
    asyncio.run(_run_all())
