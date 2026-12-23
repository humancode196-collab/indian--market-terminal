"""Single shared Redis subscriber, 150ms coalescer, slow-client drop for WS."""

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Protocol, cast

import redis.asyncio as aioredis
from pydantic import ValidationError

from app.contracts.market import Quote
from app.contracts.ws import WSEnvelope
from app.core.settings import settings

logger = logging.getLogger("api.ws_hub")

COALESCE_INTERVAL = 0.150
HEARTBEAT_INTERVAL = 5.0
SEND_TIMEOUT = 5.0
MAX_SUBS_PER_SOCKET = 200
CLIENT_QUEUE_MAXSIZE = 512
LIVE_CHANNEL_PREFIX = "md:live:"
ALLOWED_ORIGINS = frozenset(
    {"http://127.0.0.1:5173", "http://localhost:5173"}
)

EnvelopeType = Literal[
    "subscribe", "subscribed", "snapshot", "quote", "heartbeat", "error"
]


class WebSocketLike(Protocol):
    async def send_text(self, data: str) -> None: ...

    async def close(self, code: int = 1000, reason: str | None = None) -> None: ...


class PubSubLike(Protocol):
    async def get_message(
        self, ignore_subscribe_messages: bool = False, timeout: float = 0.0
    ) -> dict[str, Any] | None: ...

    async def subscribe(self, *channels: str) -> Any: ...

    async def unsubscribe(self, *channels: str) -> Any: ...

    async def aclose(self) -> None: ...


def is_allowed_origin(origin: str | None) -> bool:
    """Allow the local frontend origins; non-browser clients send no Origin."""
    if origin is None:
        return True
    return origin in ALLOWED_ORIGINS


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _envelope_json(
    msg_type: EnvelopeType,
    *,
    instrument_id: str | None = None,
    payload: Quote | None = None,
) -> str:
    envelope = WSEnvelope(
        type=msg_type,
        instrument_id=instrument_id,
        payload=payload,
        ts=_utcnow(),
    )
    return envelope.model_dump_json()


@dataclass(eq=False)
class WSClient:
    websocket: WebSocketLike
    queue: asyncio.Queue[str]
    subscriptions: set[str] = field(default_factory=set)
    pending: dict[str, Quote] = field(default_factory=dict)
    ready: set[str] = field(default_factory=set)
    snapshot_seq: dict[str, int] = field(default_factory=dict)
    closed: bool = False
    last_heartbeat: float = field(default_factory=time.monotonic)
    send_task: asyncio.Task[None] | None = None


class WSHub:
    """Fan-out live quotes from one Redis pub/sub connection to WS clients."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        redis_client: aioredis.Redis | None = None,
        redis_url: str | None = None,
        coalesce_interval: float = COALESCE_INTERVAL,
        heartbeat_interval: float = HEARTBEAT_INTERVAL,
        send_timeout: float = SEND_TIMEOUT,
        max_subs: int = MAX_SUBS_PER_SOCKET,
        queue_maxsize: int = CLIENT_QUEUE_MAXSIZE,
    ) -> None:
        self._injected_redis = redis_client
        self._redis_url = redis_url or settings.resolved_redis_url
        self._redis: aioredis.Redis | None = None
        self._pubsub: PubSubLike | None = None
        self._listener_task: asyncio.Task[None] | None = None
        self._ticker_task: asyncio.Task[None] | None = None
        self._clients: list[WSClient] = []
        self._channels: dict[str, set[WSClient]] = {}
        self._cmd_queue: asyncio.Queue[
            tuple[str, str, asyncio.Future[None]]
        ] = asyncio.Queue()
        self._background_tasks: set[asyncio.Task[None]] = set()
        self._coalesce_interval = coalesce_interval
        self._heartbeat_interval = heartbeat_interval
        self._send_timeout = send_timeout
        self._max_subs = max_subs
        self._queue_maxsize = queue_maxsize

    async def start(self) -> None:
        if self._listener_task is not None:
            return
        if self._injected_redis is not None:
            self._redis = self._injected_redis
        else:
            self._redis = aioredis.from_url(
                self._redis_url, decode_responses=True
            )
        self._pubsub = cast(PubSubLike, self._redis.pubsub())
        self._listener_task = asyncio.create_task(self._listen_loop())
        self._ticker_task = asyncio.create_task(self._tick_loop())

    async def stop(self) -> None:
        for client in list(self._clients):
            await self._drop_client(client, "shutdown")
        for task in list(self._background_tasks):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._background_tasks.clear()
        for loop_task in (self._ticker_task, self._listener_task):
            if loop_task is not None:
                loop_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await loop_task
        self._ticker_task = None
        self._listener_task = None
        if self._pubsub is not None:
            with contextlib.suppress(Exception):
                await self._pubsub.aclose()
            self._pubsub = None
        if self._redis is not None:
            if self._injected_redis is None:
                with contextlib.suppress(Exception):
                    await self._redis.aclose()
            self._redis = None

    async def register(self, websocket: WebSocketLike) -> WSClient:
        client = WSClient(
            websocket=websocket,
            queue=asyncio.Queue(maxsize=self._queue_maxsize),
        )
        self._clients.append(client)
        client.send_task = asyncio.create_task(self._send_loop(client))
        return client

    async def unregister(self, client: WSClient) -> None:
        await self._drop_client(client, "closed")

    async def subscribe(self, client: WSClient, instrument_id: str) -> bool:
        """Subscribe flow: live sub -> buffer -> snap:* -> snapshot -> quotes.

        Returns False if the client is closed, the subscription limit is hit,
        or the shared pub/sub subscribe failed.
        """
        if client.closed or (
            instrument_id not in client.subscriptions
            and len(client.subscriptions) >= self._max_subs
        ):
            return False
        if instrument_id in client.subscriptions:
            return True

        channel = f"{LIVE_CHANNEL_PREFIX}{instrument_id}"
        client.subscriptions.add(instrument_id)
        subscribers = self._channels.setdefault(channel, set())
        first_subscriber = not subscribers
        subscribers.add(client)

        if first_subscriber:
            try:
                await self._send_command("subscribe", channel)
            except Exception as exc:
                logger.warning(
                    "WS pubsub subscribe failed: %s", type(exc).__name__
                )
                self._release_channel(client, instrument_id)
                client.subscriptions.discard(instrument_id)
                return False

        # Listener is now buffering live quotes into client.pending.
        if not self._enqueue(
            client,
            _envelope_json("subscribed", instrument_id=instrument_id),
        ):
            return False

        snapshot = await self._read_snapshot(instrument_id)
        snapshot_seq = 0
        if snapshot is not None:
            snapshot_seq = snapshot.seq
            if not self._enqueue(
                client,
                _envelope_json(
                    "snapshot",
                    instrument_id=instrument_id,
                    payload=snapshot,
                ),
            ):
                return False

        client.snapshot_seq[instrument_id] = snapshot_seq
        client.ready.add(instrument_id)
        self._flush_pending(client)
        return True

    def send_error(
        self, client: WSClient, instrument_id: str | None = None
    ) -> None:
        self._enqueue(
            client, _envelope_json("error", instrument_id=instrument_id)
        )

    async def _read_snapshot(self, instrument_id: str) -> Quote | None:
        if self._redis is None:
            return None
        try:
            raw: Any = await self._redis.hget(
                f"snap:{instrument_id}", "quote"
            )
        except Exception as exc:
            logger.warning("Snapshot read failed: %s", type(exc).__name__)
            return None
        if not raw:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode()
        try:
            return Quote.model_validate_json(raw)
        except ValidationError:
            logger.warning("Malformed snapshot for %s", instrument_id)
            return None

    async def _send_loop(self, client: WSClient) -> None:
        try:
            while not client.closed:
                frame = await client.queue.get()
                try:
                    await asyncio.wait_for(
                        client.websocket.send_text(frame),
                        timeout=self._send_timeout,
                    )
                except asyncio.CancelledError:
                    raise
                except TimeoutError:
                    logger.warning("WS slow client dropped (send timeout)")
                    await self._drop_client(client, "slow_client_timeout")
                    return
                except Exception as exc:
                    logger.warning(
                        "WS send error: %s", type(exc).__name__
                    )
                    await self._drop_client(client, "send_error")
                    return
        except asyncio.CancelledError:
            raise

    async def _tick_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._coalesce_interval)
                now = time.monotonic()
                for client in list(self._clients):
                    if client.closed:
                        continue
                    self._flush_pending(client)
                    if now - client.last_heartbeat >= self._heartbeat_interval:
                        client.last_heartbeat = now
                        self._enqueue(client, _envelope_json("heartbeat"))
        except asyncio.CancelledError:
            raise

    def _flush_pending(self, client: WSClient) -> None:
        if client.closed:
            return
        for instrument_id, quote in list(client.pending.items()):
            if instrument_id not in client.ready:
                continue
            client.pending.pop(instrument_id, None)
            if quote.seq <= client.snapshot_seq.get(instrument_id, 0):
                continue
            if not self._enqueue(
                client,
                _envelope_json(
                    "quote", instrument_id=instrument_id, payload=quote
                ),
            ):
                return

    async def _listen_loop(self) -> None:
        try:
            while True:
                await self._apply_commands()
                if self._pubsub is None:
                    await asyncio.sleep(0.05)
                    continue
                try:
                    message = await self._pubsub.get_message(
                        ignore_subscribe_messages=True, timeout=0.05
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "WS pubsub read error: %s", type(exc).__name__
                    )
                    await asyncio.sleep(0.5)
                    continue
                if message is not None:
                    self._handle_message(message)
        except asyncio.CancelledError:
            raise

    async def _apply_commands(self) -> None:
        while True:
            try:
                op, channel, future = self._cmd_queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            if future.done():
                continue
            try:
                if self._pubsub is None:
                    raise RuntimeError("WSHub not started")
                if op == "subscribe":
                    await self._pubsub.subscribe(channel)
                else:
                    await self._pubsub.unsubscribe(channel)
            except Exception as exc:
                future.set_exception(exc)
            else:
                future.set_result(None)

    async def _send_command(self, op: str, channel: str) -> None:
        if self._listener_task is None:
            raise RuntimeError("WSHub not started")
        future: asyncio.Future[None] = (
            asyncio.get_running_loop().create_future()
        )
        await self._cmd_queue.put((op, channel, future))
        await future

    def _handle_message(self, message: dict[str, Any]) -> None:
        if message.get("type") != "message":
            return
        channel = message.get("channel")
        data = message.get("data")
        if isinstance(channel, bytes):
            channel = channel.decode()
        if isinstance(data, bytes):
            data = data.decode()
        if not isinstance(channel, str) or not isinstance(data, str):
            return
        if not channel.startswith(LIVE_CHANNEL_PREFIX):
            return
        instrument_id = channel[len(LIVE_CHANNEL_PREFIX) :]
        try:
            quote = Quote.model_validate_json(data)
        except ValidationError:
            logger.warning("Dropping malformed live quote on %s", channel)
            return
        for client in self._channels.get(channel, ()):
            if client.closed or instrument_id not in client.subscriptions:
                continue
            if (
                instrument_id in client.ready
                and quote.seq
                <= client.snapshot_seq.get(instrument_id, 0)
            ):
                continue
            existing = client.pending.get(instrument_id)
            if existing is None or quote.seq > existing.seq:
                client.pending[instrument_id] = quote

    def _release_channel(self, client: WSClient, instrument_id: str) -> None:
        channel = f"{LIVE_CHANNEL_PREFIX}{instrument_id}"
        subscribers = self._channels.get(channel)
        if subscribers is None:
            return
        subscribers.discard(client)
        if not subscribers:
            self._channels.pop(channel, None)
            if self._listener_task is not None:
                task = asyncio.create_task(self._safe_unsubscribe(channel))
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)

    async def _safe_unsubscribe(self, channel: str) -> None:
        with contextlib.suppress(Exception):
            await self._send_command("unsubscribe", channel)

    def _enqueue(self, client: WSClient, frame: str) -> bool:
        if client.closed:
            return False
        try:
            client.queue.put_nowait(frame)
        except asyncio.QueueFull:
            self._schedule_drop(client, "slow_client_buffer_full")
            return False
        return True

    def _schedule_drop(self, client: WSClient, reason: str) -> None:
        if client.closed:
            return
        client.closed = True
        task = asyncio.create_task(self._cleanup_client(client, reason))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _drop_client(self, client: WSClient, reason: str) -> None:
        if client.closed:
            return
        client.closed = True
        await self._cleanup_client(client, reason)

    async def _cleanup_client(self, client: WSClient, reason: str) -> None:
        if client in self._clients:
            self._clients.remove(client)
        for instrument_id in list(client.subscriptions):
            self._release_channel(client, instrument_id)
        client.subscriptions.clear()
        client.pending.clear()
        client.ready.clear()
        task = client.send_task
        client.send_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        with contextlib.suppress(Exception):
            await client.websocket.close(code=1000)
        logger.info("WS client dropped: %s", reason)
