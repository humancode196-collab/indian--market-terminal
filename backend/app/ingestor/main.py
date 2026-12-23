"""Process 1: runs active MarketDataProvider -> XADD md:ticks."""

import asyncio
import json
import logging
from typing import AsyncIterator

import redis.asyncio as aioredis

from app.contracts.market import Tick
from app.core.settings import ModeIsolationError, Settings, settings
from app.providers.base import MarketDataProvider

logger = logging.getLogger("ingestor")

STREAM = "md:ticks"
MAXLEN = 2_000_000


async def _load_provider_map(source: str) -> dict[str, str]:
    """Read persisted broker token -> canonical instrument mapping (read-only)."""
    from sqlalchemy import select

    from app.db.engine import AsyncSessionLocal
    from app.db.models import ProviderInstrument

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ProviderInstrument).where(ProviderInstrument.source == source)
        )
        rows = result.scalars().all()
    return {row.provider_token: row.instrument_id for row in rows}


def provider_for_mode(
    settings_obj: Settings | None = None,
    instrument_maps: dict[str, dict[str, str]] | None = None,
) -> MarketDataProvider:
    active = settings_obj or settings
    active.validate_mode_isolation()

    if active.DATA_MODE == "mock":
        from app.providers.mock_market import MockTickProvider

        return MockTickProvider()

    provider = active.resolved_provider
    maps = instrument_maps or {}
    if provider == "upstox":
        from app.providers.upstox import UpstoxProvider

        return UpstoxProvider.from_settings(active, maps.get("upstox", {}))
    if provider == "angel_one":
        from app.providers.angel_one import AngelOneProvider

        return AngelOneProvider.from_settings(active, maps.get("angel_one", {}))
    raise ModeIsolationError(f"Unknown live market data provider: {provider!r}")


async def build_provider(active: Settings | None = None) -> MarketDataProvider:
    """Create the mode-selected provider and load live broker token maps."""
    cfg = active or settings
    cfg.validate_mode_isolation()
    if cfg.DATA_MODE == "mock":
        return provider_for_mode(cfg)
    source = cfg.resolved_provider
    mapping = await _load_provider_map(source)
    return provider_for_mode(cfg, {source: mapping})


async def write_ticks(r: aioredis.Redis, ticks: AsyncIterator[Tick]) -> None:
    async for tick in ticks:
        payload = tick.model_dump(mode="json")
        await r.xadd(
            STREAM, {"tick": json.dumps(payload)}, maxlen=MAXLEN, approximate=True
        )


async def main() -> None:
    settings.validate_mode_isolation()
    r = aioredis.from_url(settings.resolved_redis_url, decode_responses=True)
    provider = await build_provider()
    logger.info(
        "Ingestor started: mode=%s provider=%s",
        settings.DATA_MODE,
        type(provider).__name__,
    )
    try:
        await write_ticks(r, provider.ticks())
    finally:
        await provider.close()
        await r.close()


if __name__ == "__main__":
    asyncio.run(main())
