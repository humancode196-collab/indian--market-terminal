"""Mock provider determinism: same seed -> identical tick sequence."""

import asyncio

from app.providers.mock_market import MockTickProvider


async def _collect(provider, count: int):
    ticks = []
    async for tick in provider.ticks():
        ticks.append(tick)
        if len(ticks) >= count:
            break
    return ticks


def test_same_seed_identical_ticks():
    p1 = MockTickProvider(seed=42)
    p2 = MockTickProvider(seed=42)
    t1 = asyncio.run(_collect(p1, 10))
    t2 = asyncio.run(_collect(p2, 10))
    assert [t.model_dump() for t in t1] == [t.model_dump() for t in t2]


def test_different_seed_different_ticks():
    p1 = MockTickProvider(seed=42)
    p2 = MockTickProvider(seed=99)
    t1 = asyncio.run(_collect(p1, 10))
    t2 = asyncio.run(_collect(p2, 10))
    assert [t.model_dump() for t in t1] != [t.model_dump() for t in t2]


def test_instrument_id_format():
    p = MockTickProvider(seed=42)
    ticks = asyncio.run(_collect(p, 1))
    import re
    assert re.match(r"^(NSE|BSE):[A-Z0-9&-]+$", ticks[0].instrument_id)
