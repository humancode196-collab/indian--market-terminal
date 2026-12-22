"""WSHub unit tests: snapshot/update race, coalescing, slow-client drop."""

import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, cast

from app.api.ws_hub import (
    COALESCE_INTERVAL,
    HEARTBEAT_INTERVAL,
    SEND_TIMEOUT,
    WSClient,
    WSHub,
    is_allowed_origin,
)
from app.contracts.market import Quote

INST = "NSE:M&M"
CHANNEL = f"md:live:{INST}"
SNAP_KEY = f"snap:{INST}"


def make_quote(seq: int, ltp: str = "100") -> Quote:
    now = datetime(2026, 12, 22, 4, 30, tzinfo=timezone.utc)
    return Quote(
        instrument_id=INST,
        ltp=Decimal(ltp),
        exchange_ts=now,
        received_ts=now,
        seq=seq,
    )


class FakePubSub:
    def __init__(self) -> None:
        self.channels: set[str] = set()
        self.messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.subscribed: list[str] = []

    async def subscribe(self, *channels: str) -> None:
        self.channels.update(channels)
        self.subscribed.extend(channels)

    async def unsubscribe(self, *channels: str) -> None:
        self.channels.difference_update(channels)

    async def get_message(
        self,
        ignore_subscribe_messages: bool = False,
        timeout: float = 0.0,
    ) -> dict[str, Any] | None:
        _ = ignore_subscribe_messages
        try:
            return self.messages.get_nowait()
        except asyncio.QueueEmpty:
            await asyncio.sleep(min(timeout, 0.005) if timeout else 0)
            return None

    async def aclose(self) -> None:
        return None


class FakeRedis:
    def __init__(self) -> None:
        self.snapshots: dict[str, str] = {}
        self.pubsub_obj = FakePubSub()
        self.snapshot_gate: asyncio.Event | None = None

    def pubsub(self) -> FakePubSub:
        return self.pubsub_obj

    async def hget(self, key: str, field: str) -> str | None:
        if self.snapshot_gate is not None:
            await self.snapshot_gate.wait()
        if field != "quote":
            return None
        return self.snapshots.get(key)

    def publish(self, channel: str, data: str) -> None:
        if channel in self.pubsub_obj.channels:
            self.pubsub_obj.messages.put_nowait(
                {"type": "message", "channel": channel, "data": data}
            )


class FakeWebSocket:
    def __init__(self, *, block: bool = False) -> None:
        self.sent: list[str] = []
        self.closed = False
        self.close_codes: list[int] = []
        self._block_event = asyncio.Event() if block else None

    async def send_text(self, data: str) -> None:
        if self._block_event is not None:
            await self._block_event.wait()
        self.sent.append(data)

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        _ = reason
        self.closed = True
        self.close_codes.append(code)


def _hub(
    redis: FakeRedis,
    *,
    coalesce_interval: float = 0.02,
    heartbeat_interval: float = 10.0,
    send_timeout: float = 1.0,
    max_subs: int = 200,
) -> WSHub:
    return WSHub(
        redis_client=cast(Any, redis),
        coalesce_interval=coalesce_interval,
        heartbeat_interval=heartbeat_interval,
        send_timeout=send_timeout,
        max_subs=max_subs,
    )


def _frames(ws: FakeWebSocket) -> list[dict[str, Any]]:
    return [json.loads(frame) for frame in ws.sent]


async def _scenario_snapshot_update_race() -> None:
    redis = FakeRedis()
    redis.snapshots[SNAP_KEY] = make_quote(5).model_dump_json()
    redis.snapshot_gate = asyncio.Event()
    hub = _hub(redis)
    ws = FakeWebSocket()
    await hub.start()
    client = await hub.register(ws)
    try:
        subscribe_task = asyncio.create_task(hub.subscribe(client, INST))
        for _ in range(200):
            if CHANNEL in redis.pubsub_obj.channels:
                break
            await asyncio.sleep(0.005)
        else:
            raise AssertionError("pubsub channel was not subscribed")

        # Quotes arriving while snap:* is being read are buffered.
        redis.publish(CHANNEL, make_quote(6).model_dump_json())
        redis.publish(CHANNEL, make_quote(4).model_dump_json())
        redis.snapshot_gate.set()
        assert await subscribe_task
        await asyncio.sleep(0.1)

        frames = _frames(ws)
        types = [frame["type"] for frame in frames]
        assert types[:2] == ["subscribed", "snapshot"]
        assert frames[1]["payload"]["seq"] == 5
        quotes = [f["payload"]["seq"] for f in frames if f["type"] == "quote"]
        # Buffered quote with higher seq is flushed after snapshot; stale dropped.
        assert quotes == [6]
    finally:
        await hub.unregister(client)
        await hub.stop()


async def _scenario_coalesce_quotes() -> None:
    redis = FakeRedis()
    hub = _hub(redis, coalesce_interval=0.05)
    ws = FakeWebSocket()
    await hub.start()
    client = await hub.register(ws)
    try:
        assert await hub.subscribe(client, INST)
        await asyncio.sleep(0.08)
        for seq in (1, 2, 3):
            redis.publish(CHANNEL, make_quote(seq).model_dump_json())
        await asyncio.sleep(0.2)

        quotes = [
            frame["payload"]["seq"]
            for frame in _frames(ws)
            if frame["type"] == "quote"
        ]
        # Coalesced across the 150ms boundary: only the latest quote per flush.
        assert quotes == [3]
    finally:
        await hub.unregister(client)
        await hub.stop()


async def _scenario_slow_client_drop() -> None:
    redis = FakeRedis()
    # Use the real 5s send timeout (blueprint slow-client gate).
    hub = _hub(redis, send_timeout=SEND_TIMEOUT)
    ws = FakeWebSocket(block=True)
    await hub.start()
    client = await hub.register(ws)
    try:
        assert await hub.subscribe(client, INST)
        for _ in range(140):
            if client.closed and ws.closed:
                break
            await asyncio.sleep(0.05)
        assert client.closed
        assert ws.closed
        assert client not in hub._clients
    finally:
        await hub.unregister(client)
        await hub.stop()


async def _scenario_heartbeat() -> None:
    redis = FakeRedis()
    hub = _hub(redis, coalesce_interval=0.02, heartbeat_interval=0.06)
    ws = FakeWebSocket()
    await hub.start()
    client = await hub.register(ws)
    try:
        await asyncio.sleep(0.2)
        types = [frame["type"] for frame in _frames(ws)]
        assert "heartbeat" in types
    finally:
        await hub.unregister(client)
        await hub.stop()


async def _scenario_subscription_limit() -> None:
    redis = FakeRedis()
    hub = _hub(redis, max_subs=2)
    ws = FakeWebSocket()
    await hub.start()
    client = await hub.register(ws)
    try:
        assert await hub.subscribe(client, "NSE:AAA")
        assert await hub.subscribe(client, "NSE:BBB")
        assert not await hub.subscribe(client, "NSE:CCC")
        # Re-subscribing an existing instrument does not count twice.
        assert await hub.subscribe(client, "NSE:AAA")
        assert isinstance(client, WSClient)
    finally:
        await hub.unregister(client)
        await hub.stop()


def test_constants_match_blueprint():
    assert SEND_TIMEOUT == 5.0
    assert HEARTBEAT_INTERVAL == 5.0
    assert COALESCE_INTERVAL == 0.150


def test_origin_check():
    assert is_allowed_origin("http://127.0.0.1:5173")
    assert is_allowed_origin("http://localhost:5173")
    assert is_allowed_origin(None)
    assert not is_allowed_origin("http://evil.example")
    assert not is_allowed_origin("null")


def test_snapshot_update_race_buffers_and_filters_quotes():
    asyncio.run(_scenario_snapshot_update_race())


def test_quotes_are_coalesced_to_latest():
    asyncio.run(_scenario_coalesce_quotes())


def test_slow_client_disconnects_after_send_timeout():
    asyncio.run(_scenario_slow_client_drop())


def test_heartbeat_frames_are_sent():
    asyncio.run(_scenario_heartbeat())


def test_subscription_limit_per_socket():
    asyncio.run(_scenario_subscription_limit())
