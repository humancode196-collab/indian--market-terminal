"""Deterministic replay provider for recorded tick frames.

Reads JSONL frames where each line is either a normalised Tick object or a
Redis-stream-style ``{"tick": {...}}`` wrapper. Same file -> identical stream.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

from app.contracts.market import Tick
from app.providers.base import MarketDataProvider


class ReplayProvider(MarketDataProvider):
    """Replay recorded ticks in file order (no live network access)."""

    def __init__(
        self,
        frames_path: str | Path,
        *,
        speed: float = 0.0,
        loop: bool = False,
    ) -> None:
        if speed < 0:
            raise ValueError("speed must be >= 0")
        self._path = Path(frames_path)
        self._speed = speed
        self._loop = loop
        self._frames: list[Tick] = self._load_frames(self._path)

    @staticmethod
    def _load_frames(path: Path) -> list[Tick]:
        frames: list[Tick] = []
        for line_no, raw in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: invalid JSON") from exc
            if isinstance(payload, dict) and "tick" in payload:
                payload = payload["tick"]
            try:
                frames.append(Tick.model_validate(payload))
            except Exception as exc:
                raise ValueError(f"{path}:{line_no}: invalid tick frame") from exc
        return frames

    def provider_instruments(self) -> dict[str, str]:
        return {
            tick.instrument_id: tick.instrument_id
            for tick in self._frames
        }

    async def ticks(self) -> AsyncIterator[Tick]:
        if not self._frames:
            return
        while True:
            previous_ts: float | None = None
            for tick in self._frames:
                ts = tick.exchange_ts.timestamp()
                if self._speed > 0 and previous_ts is not None:
                    delay = max(0.0, (ts - previous_ts) / self._speed)
                    if delay:
                        await asyncio.sleep(delay)
                previous_ts = ts
                yield tick
            if not self._loop:
                return

    async def is_market_open(self) -> bool:
        return bool(self._frames)
