"""WS end-to-end test: /ws/market-data subscribe flow, origin, live quotes."""

import asyncio
import json
import socket
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
import redis.asyncio as aioredis
import uvicorn
import websockets
from sqlalchemy import delete
from websockets.exceptions import InvalidStatus

from app.api.main import create_app
from app.contracts.market import Quote
from app.core.settings import settings
from app.db.engine import AsyncSessionLocal, engine
from app.db.models import Instrument
from app.db.repositories.instruments import get_instrument

MM = "NSE:M&M"
CHANNEL = f"md:live:{MM}"
SNAP_KEY = f"snap:{MM}"


def make_quote(seq: int, ltp: str = "100") -> Quote:
    now = datetime(2026, 12, 22, 4, 30, tzinfo=timezone.utc)
    return Quote(
        instrument_id=MM,
        ltp=Decimal(ltp),
        exchange_ts=now,
        received_ts=now,
        seq=seq,
    )


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


async def _seed() -> bool:
    async with AsyncSessionLocal() as session:
        if await get_instrument(session, MM) is not None:
            return False
        session.add(
            Instrument(
                instrument_id=MM,
                exchange="NSE",
                symbol="M&M",
                name="Mahindra & Mahindra Ltd",
                active=True,
            )
        )
        await session.commit()
    return True


async def _cleanup(created: bool, redis: aioredis.Redis) -> None:
    await redis.delete(SNAP_KEY)
    async with AsyncSessionLocal() as session:
        if created:
            await session.execute(
                delete(Instrument).where(Instrument.instrument_id == MM)
            )
            await session.commit()


async def _recv(ws: Any, timeout: float = 3.0) -> dict[str, Any]:
    raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
    return dict(json.loads(raw))


async def _recv_type(
    ws: Any, expected: str, timeout: float = 3.0
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise AssertionError(f"no {expected} frame received")
        frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=remaining))
        if frame.get("type") == expected:
            return dict(frame)


async def _scenario() -> None:
    created = await _seed()
    redis = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    port = _free_port()
    app = create_app()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="on",
        )
    )
    server_task = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started

        await redis.hset(SNAP_KEY, "quote", make_quote(5).model_dump_json())

        uri = f"ws://127.0.0.1:{port}/ws/market-data"
        with pytest.raises(InvalidStatus):
            async with websockets.connect(
                uri, origin="http://evil.example", proxy=None
            ):
                pass

        async with websockets.connect(
            uri, origin="http://127.0.0.1:5173", proxy=None
        ) as ws:
            await ws.send(
                json.dumps(
                    {"v": 1, "type": "subscribe", "instrument_id": MM}
                )
            )
            first = await _recv(ws)
            second = await _recv(ws)
            assert first["type"] == "subscribed"
            assert second["type"] == "snapshot"
            assert second["payload"]["seq"] == 5

            await redis.publish(CHANNEL, make_quote(6).model_dump_json())
            frame = await _recv_type(ws, "quote")
            assert frame["instrument_id"] == MM
            assert frame["payload"]["seq"] == 6

            # Stale seq is dropped; the newer quote still flows afterwards.
            await redis.publish(CHANNEL, make_quote(4).model_dump_json())
            await redis.publish(CHANNEL, make_quote(7).model_dump_json())
            frame = await _recv_type(ws, "quote")
            assert frame["payload"]["seq"] == 7
            await redis.publish(CHANNEL, make_quote(8).model_dump_json())
            frame = await _recv_type(ws, "quote")
            assert frame["payload"]["seq"] == 8

            await ws.send(
                json.dumps(
                    {
                        "v": 1,
                        "type": "subscribe",
                        "instrument_id": "NSE:NOPE",
                    }
                )
            )
            error = await _recv_type(ws, "error")
            assert error["instrument_id"] == "NSE:NOPE"

            await ws.send("not json")
            await _recv_type(ws, "error")
    finally:
        server.should_exit = True
        await asyncio.wait_for(server_task, timeout=5)
        await _cleanup(created, redis)
        await redis.aclose()


async def _run() -> None:
    try:
        await _scenario()
    finally:
        await engine.dispose()


def test_ws_market_data_subscribe_snapshot_and_live():
    asyncio.run(_run())
