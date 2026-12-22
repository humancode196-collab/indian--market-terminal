"""Process 2: XREADGROUP loop, pending reclaim, SIGTERM flush."""

import asyncio
import logging
import signal

from app.db.repositories.candles import upsert_candles_batch
from app.processor.candle_builder import candle_builder
from app.processor.redis_store import RedisStore, create_redis_store

logger = logging.getLogger("processor.main")

FLUSH_INTERVAL = 2.0  # seconds


class Processor:
    def __init__(self) -> None:
        self._store: RedisStore | None = None
        self._running = False
        self._flush_task: asyncio.Task[None] | None = None
        self._shutdown = asyncio.Event()

    async def start(self) -> None:
        self._store = await create_redis_store()
        self._running = True
        self._flush_task = asyncio.create_task(self._periodic_flush())
        logger.info("Processor started")
        await self._run_loop()

    async def _run_loop(self) -> None:
        while self._running and not self._shutdown.is_set():
            try:
                assert self._store is not None, "RedisStore not initialized"
                batch = await self._store.read_pending_and_new(count=1000)
                if batch:
                    committed, ack_ids = await self._store.process_batch(batch)
                    if committed:
                        for inst_id, entry_ids in committed.items():
                            flushed = candle_builder.flush_all()
                            if inst_id in flushed:
                                time, o, h, low_, c, v, _ = flushed[inst_id]
                                await upsert_candles_batch(
                                    inst_id, [(time, o, h, low_, c, v, entry_ids)]
                                )
                    if ack_ids:
                        await self._store.ack_entries(ack_ids)
                else:
                    # No data, brief sleep to prevent busy loop
                    await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Processor loop error: %s", exc)
                await asyncio.sleep(1)

    async def _periodic_flush(self) -> None:
        """Flush completed candles every FLUSH_INTERVAL seconds."""
        while self._running and not self._shutdown.is_set():
            await asyncio.sleep(FLUSH_INTERVAL)
            try:
                flushed = candle_builder.flush_all()
                for inst_id, (time, o, h, low_, c, v, entry_ids) in flushed.items():
                    await upsert_candles_batch(
                        inst_id, [(time, o, h, low_, c, v, entry_ids)]
                    )
            except Exception as exc:
                logger.error("Periodic flush error: %s", exc)

    async def shutdown(self) -> None:
        logger.info("Processor shutdown initiated")
        self._running = False
        self._shutdown.set()

        # Flush any remaining candles
        try:
            flushed = candle_builder.flush_all()
            for inst_id, (time, o, h, low_, c, v, entry_ids) in flushed.items():
                await upsert_candles_batch(
                    inst_id, [(time, o, h, low_, c, v, entry_ids)]
                )
        except Exception as exc:
            logger.error("Shutdown flush error: %s", exc)

        if self._flush_task:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass

        if self._store:
            await self._store._r.close()


async def main() -> None:
    processor = Processor()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, lambda: asyncio.create_task(processor.shutdown()))

    try:
        await processor.start()
    except asyncio.CancelledError:
        pass
    finally:
        await processor.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
