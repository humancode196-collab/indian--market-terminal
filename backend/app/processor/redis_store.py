"""Lua loader, snapshot reader, XACK batch coordinator."""

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import redis.asyncio as aioredis
from redis.exceptions import NoScriptError

from app.core.settings import settings

if TYPE_CHECKING:
    from redis.asyncio import Redis  # noqa: F401

logger = logging.getLogger("processor.redis_store")

STREAM = "md:ticks"
CONSUMER_GROUP = "processor"
CONSUMER_NAME = "processor-1"


class RedisStore:
    def __init__(self, redis_client: aioredis.Redis) -> None:
        self._r = redis_client
        self._lua_sha: str | None = None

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

    async def read_pending_and_new(
        self, count: int = 1000
    ) -> list[tuple[str, str, str]]:
        """Read pending entries first (XAUTOCLAIM), then new entries (XREADGROUP >).

        Returns list of (entry_id, instrument_id, tick_json).
        """
        # First, claim pending entries that have been idle > 5 seconds
        claimed = await self._r.xautoclaim(
            STREAM,
            CONSUMER_GROUP,
            CONSUMER_NAME,
            min_idle_time=5000,
            start_id="0",
            count=count,
        )
        entries: list[tuple[str, dict[str, str]]] = claimed[1] if claimed else []

        # Then read new entries
        new_entries = await self._r.xreadgroup(
            CONSUMER_GROUP, CONSUMER_NAME, {STREAM: ">"}, count=count, block=1000
        )

        all_entries: list[tuple[str, dict[str, str]]] = []
        for _stream, stream_entries in (new_entries or []):  # type: ignore[misc]
            all_entries.extend(stream_entries)  # type: ignore[arg-type]
        all_entries.extend(entries)

        result: list[tuple[str, str, str]] = []
        for entry_id, fields in all_entries:
            tick_json = fields.get("tick") or fields.get(b"tick")  # type: ignore[call-overload]
            if isinstance(tick_json, bytes):
                tick_json = tick_json.decode()
            # Extract instrument_id from tick JSON for routing
            tick_data = json.loads(tick_json or "{}")
            instrument_id = tick_data.get("instrument_id")
            if instrument_id:
                result.append((entry_id, instrument_id, tick_json))
        return result

    async def process_batch(
        self, batch: list[tuple[str, str, str]]
    ) -> tuple[dict[str, list[str]], list[str]]:
        """Process a batch of entries through Lua script.

        Returns (committed_by_instrument, ack_entry_ids)
        """
        if not batch:
            return {}, []

        sha = await self.load_lua()
        committed: dict[str, list[str]] = {}
        ack_ids: list[str] = []

        for entry_id, instrument_id, tick_json in batch:
            snap_key = f"snap:{instrument_id}"
            channel = f"md:live:{instrument_id}"
            try:
                result = await self._r.evalsha(
                    sha, 2, snap_key, channel, entry_id, tick_json
                )
                status = int(result[0])
                if status == 1:
                    # Successfully processed
                    committed.setdefault(instrument_id, []).append(entry_id)
                    ack_ids.append(entry_id)
                elif status == 0:
                    # Duplicate - still ack to move forward
                    ack_ids.append(entry_id)
            except NoScriptError:
                # Script was flushed, reload and retry
                self._lua_sha = None
                sha = await self.load_lua()
                result = await self._r.evalsha(
                    sha, 2, snap_key, channel, entry_id, tick_json
                )
                status = int(result[0])
                if status == 1:
                    committed.setdefault(instrument_id, []).append(entry_id)
                    ack_ids.append(entry_id)
                elif status == 0:
                    ack_ids.append(entry_id)

        return committed, ack_ids

    async def ack_entries(self, entry_ids: list[str]) -> None:
        """Acknowledge processed entries."""
        if entry_ids:
            await self._r.xack(STREAM, CONSUMER_GROUP, *entry_ids)

    async def get_snapshot(self, instrument_id: str) -> dict[str, str] | None:
        """Read latest snapshot for an instrument."""
        data = await self._r.hgetall(f"snap:{instrument_id}")
        if not data:
            return None
        quote_json = data.get("quote") or data.get(b"quote") or "{}"
        return json.loads(quote_json)  # type: ignore[no-any-return]

    async def subscribe_live(self, instrument_ids: list[str]) -> aioredis.client.PubSub:
        """Subscribe to live quote channels. Returns pubsub object."""
        pubsub = self._r.pubsub()
        channels = [f"md:live:{iid}" for iid in instrument_ids]
        await pubsub.subscribe(*channels)
        return pubsub


async def create_redis_store() -> RedisStore:
    """Factory to create and initialize RedisStore."""
    r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    store = RedisStore(r)
    await store.ensure_consumer_group()
    return store
