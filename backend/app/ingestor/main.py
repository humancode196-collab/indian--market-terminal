"""Process 1: runs active MarketDataProvider -> XADD md:ticks."""

import asyncio
import json
import logging
from typing import AsyncIterator

import redis.asyncio as aioredis

from app.contracts.market import Tick
from app.core.settings import settings
from app.providers.base import MarketDataProvider

logger = logging.getLogger("ingestor")

STREAM = "md:ticks"
MAXLEN = 2_000_000


def provider_for_mode() -> MarketDataProvider:
    if settings.DATA_MODE == "mock":
        from app.providers.mock_market import MockTickProvider
        return MockTickProvider()
    raise ValueError(f"Unknown DATA_MODE: {settings.DATA_MODE}")


async def write_ticks(r: aioredis.Redis, ticks: AsyncIterator[Tick]) -> None:
    async for tick in ticks:
        payload = tick.model_dump(mode="json")
        await r.xadd(
            STREAM, {"tick": json.dumps(payload)}, maxlen=MAXLEN, approximate=True
        )


async def main() -> None:
    r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    provider = provider_for_mode()
    logger.info(
        "Ingestor started: mode=%s provider=%s",
        settings.DATA_MODE,
        type(provider).__name__,
    )
    try:
        await write_ticks(r, provider.ticks())
    finally:
        await r.close()


if __name__ == "__main__":
    asyncio.run(main())
