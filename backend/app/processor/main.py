"""Process 2: pending reclaim, XREADGROUP loop, candle commit -> XACK, SIGTERM flush."""

import asyncio
import logging
import signal

from app.core.calendar import calendar
from app.db.repositories.candles import upsert_candles_batch
from app.processor.candle_builder import BuiltCandle, CandleBuilder, candle_builder
from app.processor.redis_store import (
    ProcessedEntry,
    RedisStore,
    create_redis_store,
)

logger = logging.getLogger("processor.main")

FLUSH_INTERVAL = 2.0  # seconds


class Processor:
    def __init__(self, builder: CandleBuilder | None = None) -> None:
        self._store: RedisStore | None = None
        self._builder = builder or candle_builder
        self._running = False
        self._flush_task: asyncio.Task[None] | None = None
        self._shutdown = asyncio.Event()
        self._commit_lock = asyncio.Lock()

    async def start(self) -> None:
        self._store = await create_redis_store()
        self._running = True
        self._flush_task = asyncio.create_task(self._periodic_flush())
        logger.info("Processor started")

        # Blueprint: reclaim pending entries before reading new entries.
        pending = await self._store.reclaim_pending()
        if pending:
            logger.info("Reclaiming %d pending entries", len(pending))
            await self._process_entries(pending)

        await self._run_loop()

    async def _process_entries(self, entries: list[tuple[str, str]]) -> None:
        if self._store is None:
            raise RuntimeError("RedisStore not initialized")
        processed: list[ProcessedEntry] = await self._store.process_batch(entries)
        for item in processed:
            tracked = self._builder.add_tick(
                item.tick,
                item.entry_id,
                calendar,
                volume_delta=item.volume_delta,
            )
            if not tracked:
                # Non-continuous or late tick: snapshot updated by Lua, no
                # candle row to wait for, so ACK it now.
                await self._store.ack_entries([(item.entry_id, item.instrument_id)])
        await self._commit_closed()

    async def _commit_closed(self) -> None:
        if self._store is None:
            raise RuntimeError("RedisStore not initialized")
        async with self._commit_lock:
            closed = self._builder.flush_closed()
            remaining: dict[str, list[BuiltCandle]] = dict(closed)
            try:
                for inst_id, candles in closed.items():
                    rows = [candle.as_row() for candle in candles]
                    await upsert_candles_batch(inst_id, rows)
                    entry_pairs = [
                        (entry_id, inst_id)
                        for candle in candles
                        for entry_id in candle.entry_ids
                    ]
                    # XACK only the entry IDs covered by this committed batch.
                    await self._store.ack_entries(entry_pairs)
                    remaining.pop(inst_id, None)
            except Exception:
                self._builder.requeue_closed(remaining)
                raise

    async def _periodic_flush(self) -> None:
        """Upsert in-progress candles every 2s without resetting or ACKing."""
        while self._running and not self._shutdown.is_set():
            await asyncio.sleep(FLUSH_INTERVAL)
            try:
                await self._flush_open_candles()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Periodic flush error: %s", type(exc).__name__)

    async def _flush_open_candles(self) -> None:
        """Upsert current in-progress candles; entries stay pending until close."""
        async with self._commit_lock:
            open_candles = self._builder.snapshot_open()
            for inst_id, candle in open_candles.items():
                await upsert_candles_batch(inst_id, [candle.as_row()])

    async def _run_loop(self) -> None:
        while self._running and not self._shutdown.is_set():
            if self._store is None:
                raise RuntimeError("RedisStore not initialized")
            try:
                batch = await self._store.read_new()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._shutdown.is_set():
                    break
                logger.error("Processor read error: %s", type(exc).__name__)
                await asyncio.sleep(1)
                continue
            if not batch:
                await asyncio.sleep(0.1)
                continue
            while batch and self._running and not self._shutdown.is_set():
                try:
                    await self._process_entries(batch)
                    break
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    logger.error("Processor loop error: %s", type(exc).__name__)
                    await asyncio.sleep(1)

    async def shutdown(self) -> None:
        if not self._running and self._shutdown.is_set():
            return
        logger.info("Processor shutdown initiated")
        self._running = False
        self._shutdown.set()

        # Flush in-progress candles. Their entries stay pending so a restart
        # replays them with exact deltas (no loss, no double count).
        if self._store is not None:
            try:
                await self._flush_open_candles()
            except Exception as exc:
                logger.error("Shutdown flush error: %s", type(exc).__name__)

        if self._flush_task:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass

        if self._store is not None:
            await self._store.close()


async def main() -> None:
    from app.core.settings import settings

    settings.validate_mode_isolation()
    processor = Processor()

    loop = asyncio.get_running_loop()
    shutdown_task: asyncio.Task[None] | None = None

    def request_shutdown() -> None:
        nonlocal shutdown_task
        if shutdown_task is None:
            shutdown_task = loop.create_task(processor.shutdown())

    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, request_shutdown)
    except NotImplementedError:
        # Windows ProactorEventLoop has no add_signal_handler.
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, lambda *_: request_shutdown())
            except (ValueError, OSError):
                pass

    try:
        await processor.start()
    except asyncio.CancelledError:
        pass
    finally:
        await processor.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
