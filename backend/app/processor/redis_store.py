"""Lua loader, pending reclaim, snapshot reader, XACK batch coordinator."""

import json
import logging
from pathlib import Path
from typing import Any, NamedTuple, cast

import redis.asyncio as aioredis
from pydantic import ValidationError
from redis.exceptions import NoScriptError

from app.contracts.market import Tick
from app.core.calendar import IST
from app.core.settings import settings

logger = logging.getLogger("processor.redis_store")

STREAM = "md:ticks"
CONSUMER_GROUP = "processor"
CONSUMER_NAME = "processor-1"
BATCH_SIZE = 1000
SNAPSHOT_RESULT_LEN = 3


class ProcessedEntry(NamedTuple):
    entry_id: str
    instrument_id: str
    tick: Tick
    volume_delta: int


class RedisStore:
    def __init__(self, redis_client: aioredis.Redis) -> None:
        self._r = redis_client
        self._lua_sha: str | None = None

    async def close(self) -> None:
        await self._r.aclose()

    async def load_lua(self) -> str:
        """Load and register the Lua script, return its SHA."""
        if self._lua_sha:
            return self._lua_sha

        lua_path = Path(__file__).resolve().parent / "lua_snapshot.lua"
        lua_source = lua_path.read_text(encoding="utf-8")
        self._lua_sha = await self._r.script_load(lua_source)
        logger.info("Loaded Lua script, SHA: %s", self._lua_sha)
        return self._lua_sha

    async def ensure_consumer_group(self) -> None:
        """Create consumer group if it doesn't exist."""
        try:
            await self._r.xgroup_create(STREAM, CONSUMER_GROUP, id="0", mkstream=True)
            logger.info("Created consumer group %s", CONSUMER_GROUP)
        except aioredis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
            logger.info("Consumer group %s already exists", CONSUMER_GROUP)

    @staticmethod
    def _raw_entries(response: Any) -> list[tuple[str, str]]:
        """Convert Redis stream entries to (entry_id, tick_json) pairs."""
        entries: list[tuple[str, str]] = []
        for entry_id, fields in response or []:
            tick_json = fields.get("tick") if isinstance(fields, dict) else None
            if isinstance(tick_json, bytes):
                tick_json = tick_json.decode()
            if not isinstance(tick_json, str):
                tick_json = ""
            entries.append((str(entry_id), tick_json))
        return entries

    async def reclaim_pending(
        self, count: int = BATCH_SIZE
    ) -> list[tuple[str, str]]:
        """Claim all pending entries for this consumer (startup replay)."""
        entries: list[tuple[str, str]] = []
        cursor = "0-0"
        while True:
            claimed: Any = await self._r.xautoclaim(
                STREAM,
                CONSUMER_GROUP,
                CONSUMER_NAME,
                min_idle_time=0,
                start_id=cursor,
                count=count,
            )
            if not claimed:
                break
            next_cursor = str(claimed[0])
            entries.extend(self._raw_entries(claimed[1]))
            if next_cursor in ("0-0", "0") or not claimed[1]:
                break
            cursor = next_cursor
        return entries

    async def read_new(self, count: int = BATCH_SIZE) -> list[tuple[str, str]]:
        """Read new entries from the stream group (blocks up to 1s)."""
        response: Any = await self._r.xreadgroup(
            CONSUMER_GROUP, CONSUMER_NAME, {STREAM: ">"}, count=count, block=1000
        )
        all_entries: list[tuple[str, str]] = []
        for _stream, stream_entries in response or []:
            all_entries.extend(self._raw_entries(stream_entries))
        return all_entries

    async def process_batch(
        self, batch: list[tuple[str, str]]
    ) -> list[ProcessedEntry]:
        """Validate entries and run lua_snapshot.lua for each valid tick.

        Malformed poison-pill entries are logged and dropped (XACK) so a single
        bad record cannot stall the processor forever.
        """
        if not batch:
            return []

        sha = await self.load_lua()
        processed: list[ProcessedEntry] = []
        dropped: list[str] = []

        for entry_id, tick_json in batch:
            try:
                tick = Tick.model_validate_json(tick_json)
            except (ValidationError, ValueError):
                logger.warning("Dropping malformed tick entry %s", entry_id)
                dropped.append(entry_id)
                continue

            trade_date = tick.exchange_ts.astimezone(IST).date().isoformat()
            cum_volume = "" if tick.cum_volume is None else str(tick.cum_volume)
            snap_key = f"snap:{tick.instrument_id}"
            channel = f"md:live:{tick.instrument_id}"

            try:
                result: Any = await self._eval_snapshot(
                    sha,
                    snap_key,
                    channel,
                    entry_id,
                    tick_json,
                    trade_date,
                    cum_volume,
                )
            except NoScriptError:
                self._lua_sha = None
                sha = await self.load_lua()
                result = await self._eval_snapshot(
                    sha,
                    snap_key,
                    channel,
                    entry_id,
                    tick_json,
                    trade_date,
                    cum_volume,
                )
            volume_delta = (
                int(result[2]) if len(result) == SNAPSHOT_RESULT_LEN else 0
            )
            processed.append(
                ProcessedEntry(entry_id, tick.instrument_id, tick, volume_delta)
            )

        if dropped:
            await self._r.xack(STREAM, CONSUMER_GROUP, *dropped)
        return processed

    async def _eval_snapshot(self, sha: str, *args: str) -> Any:
        return await self._r.evalsha(sha, 2, *args)

    async def ack_entries(self, entries: list[tuple[str, str]]) -> None:
        """XACK committed entry IDs and drop their replay delta fields."""
        if not entries:
            return
        entry_ids = [entry_id for entry_id, _ in entries]
        deltas_by_instrument: dict[str, list[str]] = {}
        for entry_id, instrument_id in entries:
            deltas_by_instrument.setdefault(instrument_id, []).append(
                f"d:{entry_id}"
            )
        pipe = self._r.pipeline()
        pipe.xack(STREAM, CONSUMER_GROUP, *entry_ids)
        for instrument_id, fields in deltas_by_instrument.items():
            pipe.hdel(f"snap:{instrument_id}", *fields)
        await pipe.execute()

    async def get_snapshot(self, instrument_id: str) -> dict[str, object] | None:
        """Read latest snapshot quote for an instrument."""
        data: Any = await self._r.hgetall(f"snap:{instrument_id}")
        if not data:
            return None
        quote_json = data.get("quote") or data.get(b"quote") or "{}"
        return cast(dict[str, object], json.loads(quote_json))

    async def subscribe_live(self, instrument_ids: list[str]) -> aioredis.client.PubSub:
        """Subscribe to live quote channels. Returns pubsub object."""
        pubsub = self._r.pubsub()
        channels = [f"md:live:{iid}" for iid in instrument_ids]
        await pubsub.subscribe(*channels)
        return pubsub


async def create_redis_store() -> RedisStore:
    """Factory to create and initialize RedisStore."""
    r = aioredis.from_url(settings.resolved_redis_url, decode_responses=True)
    store = RedisStore(r)
    await store.ensure_consumer_group()
    return store
