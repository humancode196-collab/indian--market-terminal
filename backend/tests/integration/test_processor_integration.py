"""Processor integration tests: commit-then-XACK, crash replay, poison pills."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import redis.asyncio as aioredis
from sqlalchemy import delete, select

from app.contracts.market import Tick
from app.core.settings import settings
from app.db.engine import AsyncSessionLocal, engine
from app.db.models import Candle1m
from app.processor import redis_store as redis_store_module
from app.processor.candle_builder import CandleBuilder
from app.processor.main import Processor
from app.processor.redis_store import create_redis_store

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")
TEST_STREAM = "md:ticks:test_processor"


def _tick(
    instrument: str, ltp: str, cum_volume: int | None, when: datetime
) -> str:
    tick = Tick(
        instrument_id=instrument,
        ltp=Decimal(ltp),
        cum_volume=cum_volume,
        exchange_ts=when,
        received_ts=when,
    )
    return json.dumps(tick.model_dump(mode="json"))


async def _cleanup(instrument: str) -> None:
    r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    await r.delete(TEST_STREAM, f"snap:{instrument}")
    await r.aclose()
    async with AsyncSessionLocal() as session:
        await session.execute(
            delete(Candle1m).where(Candle1m.instrument_id == instrument)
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


async def _scenario_commit_then_ack() -> None:
    instrument = "NSE:TESTP"
    await _cleanup(instrument)
    store = await create_redis_store()
    try:
        processor = Processor(builder=CandleBuilder())
        processor._store = store
        r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        try:
            await r.xadd(
                TEST_STREAM,
                {"tick": _tick(instrument, "100", 100, _ist(22, 10, 0, 5))},
            )
            await r.xadd(
                TEST_STREAM,
                {"tick": _tick(instrument, "102", 160, _ist(22, 10, 0, 35))},
            )
            await r.xadd(
                TEST_STREAM,
                {"tick": _tick(instrument, "101", 200, _ist(22, 10, 1, 5))},
            )

            entries = await store.read_new()
            assert len(entries) == 3
            await processor._process_entries(entries)

            rows = await _rows(instrument)
            assert len(rows) == 1
            assert rows[0].time == _ist(22, 10, 0, 0).astimezone(UTC)
            assert rows[0].open == Decimal("100")
            assert rows[0].high == Decimal("102")
            assert rows[0].low == Decimal("100")
            assert rows[0].close == Decimal("102")
            assert rows[0].volume == 60

            # 10:01 entry is still pending (open minute not committed/acked yet).
            pending = await r.xpending(TEST_STREAM, "processor")
            assert pending["pending"] == 1

            snapshot = await store.get_snapshot(instrument)
            assert snapshot is not None
            assert snapshot["seq"] == 3

            # Closing tick commits 10:01 and ACKs its entries.
            await r.xadd(
                TEST_STREAM,
                {"tick": _tick(instrument, "105", 230, _ist(22, 10, 2, 0))},
            )
            await processor._process_entries(await store.read_new())

            rows = await _rows(instrument)
            assert len(rows) == 2
            second = rows[1]
            assert second.time == _ist(22, 10, 1, 0).astimezone(UTC)
            assert second.open == Decimal("101")
            assert second.high == Decimal("101")
            assert second.low == Decimal("101")
            assert second.close == Decimal("101")
            assert second.volume == 40

            pending = await r.xpending(TEST_STREAM, "processor")
            assert pending["pending"] == 1
        finally:
            await r.aclose()
    finally:
        await store.close()
        await _cleanup(instrument)


async def _scenario_crash_replay() -> None:
    instrument = "NSE:TESTR"
    await _cleanup(instrument)
    store1 = await create_redis_store()
    try:
        r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        try:
            # Same minute: deltas 0, 60, 30 -> volume 90.
            for ltp, cum, sec in [("100", 100, 5), ("103", 160, 20), ("99", 190, 40)]:
                await r.xadd(
                    TEST_STREAM,
                    {"tick": _tick(instrument, ltp, cum, _ist(22, 10, 0, sec))},
                )

            # Crash point: Lua snapshots applied, no commit, no ACK.
            entries = await store1.read_new()
            processed = await store1.process_batch(entries)
            assert len(processed) == 3
            assert [p.volume_delta for p in processed] == [0, 60, 30]
            assert await _rows(instrument) == []
            snapshot = await store1.get_snapshot(instrument)
            assert snapshot is not None and snapshot["seq"] == 3
        finally:
            await r.aclose()
        await store1.close()

        # Restart: fresh store + fresh builder, reclaim pending entries.
        store2 = await create_redis_store()
        try:
            processor = Processor(builder=CandleBuilder())
            processor._store = store2
            r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
            try:
                pubsub = r.pubsub()
                await pubsub.subscribe(f"md:live:{instrument}")
                await pubsub.get_message(timeout=0.1)  # subscription confirm

                pending = await store2.reclaim_pending()
                assert len(pending) == 3
                await processor._process_entries(pending)

                # Replay must not publish duplicate quotes or bump seq.
                assert await pubsub.get_message(timeout=0.2) is None
                await pubsub.aclose()
                snapshot = await store2.get_snapshot(instrument)
                assert snapshot is not None and snapshot["seq"] == 3

                # No candle committed yet; replay rebuilt the open minute.
                assert await _rows(instrument) == []

                # Closing tick commits the rebuilt candle with exact volume.
                await r.xadd(
                    TEST_STREAM,
                    {"tick": _tick(instrument, "104", 220, _ist(22, 10, 1, 5))},
                )
                await processor._process_entries(await store2.read_new())

                rows = await _rows(instrument)
                assert len(rows) == 1
                row = rows[0]
                assert row.time == _ist(22, 10, 0, 0).astimezone(UTC)
                assert row.open == Decimal("100")
                assert row.high == Decimal("103")
                assert row.low == Decimal("99")
                assert row.close == Decimal("99")
                assert row.volume == 90

                snapshot = await store2.get_snapshot(instrument)
                assert snapshot is not None and snapshot["seq"] == 4
            finally:
                await r.aclose()
        finally:
            await store2.close()
    finally:
        await _cleanup(instrument)


async def _scenario_poison_pill() -> None:
    instrument = "NSE:TESTX"
    await _cleanup(instrument)
    store = await create_redis_store()
    try:
        processor = Processor(builder=CandleBuilder())
        processor._store = store
        r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        try:
            await r.xadd(TEST_STREAM, {"tick": "{not valid json"})
            await r.xadd(
                TEST_STREAM,
                {"tick": _tick(instrument, "100", 100, _ist(22, 10, 0, 5))},
            )

            entries = await store.read_new()
            assert len(entries) == 2
            await processor._process_entries(entries)

            snapshot = await store.get_snapshot(instrument)
            assert snapshot is not None and snapshot["seq"] == 1
            pending = await r.xpending(TEST_STREAM, "processor")
            # Poison entry dropped; valid open-minute entry still pending.
            assert pending["pending"] == 1

            # Processor keeps working after the bad entry.
            await r.xadd(
                TEST_STREAM,
                {"tick": _tick(instrument, "101", 120, _ist(22, 10, 0, 35))},
            )
            await processor._process_entries(await store.read_new())
            snapshot = await store.get_snapshot(instrument)
            assert snapshot is not None and snapshot["seq"] == 2
        finally:
            await r.aclose()
    finally:
        await store.close()
        await _cleanup(instrument)


def _ist(day: int, hour: int, minute: int, second: int) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=IST)


async def _run(scenario: Callable[[], Awaitable[None]]) -> None:
    try:
        await scenario()
    finally:
        await engine.dispose()


def test_processor_commits_candle_and_xack_after_commit(monkeypatch):
    monkeypatch.setattr(redis_store_module, "STREAM", TEST_STREAM)
    asyncio.run(_run(_scenario_commit_then_ack))


def test_crash_replay_zero_duplicate_quotes_or_volume_drift(monkeypatch):
    monkeypatch.setattr(redis_store_module, "STREAM", TEST_STREAM)
    asyncio.run(_run(_scenario_crash_replay))


def test_malformed_entry_is_dropped_without_stalling(monkeypatch):
    monkeypatch.setattr(redis_store_module, "STREAM", TEST_STREAM)
    asyncio.run(_run(_scenario_poison_pill))
