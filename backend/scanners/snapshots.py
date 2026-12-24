"""Strict snapshot quote decoding and read-only ``snap:*`` Redis loading.

The scanner package is isolated from core processes and never writes to Redis
or the database. Inputs are normalized to UTC and ``Decimal`` (never float).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

_INSTRUMENT_RE = re.compile(r"^(NSE|BSE):[A-Z0-9&-]+$")


class SnapshotError(ValueError):
    """Raised when a snapshot payload is malformed or inconsistent."""


def _as_decimal(value: object, field: str) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise SnapshotError(f"{field} must be Decimal/int/str, not float/bool")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        try:
            result = Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise SnapshotError(f"Invalid decimal for {field}: {value!r}") from exc
    else:
        raise SnapshotError(f"Unsupported type for {field}: {type(value).__name__}")
    if not result.is_finite():
        raise SnapshotError(f"{field} must be finite")
    return result


def _optional_decimal(value: object, field: str) -> Decimal | None:
    if value is None or value == "":
        return None
    return _as_decimal(value, field)


def _require_decimal(value: object, field: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise SnapshotError(f"{field} must be a Decimal")
    if not value.is_finite() or value <= 0:
        raise SnapshotError(f"{field} must be a positive finite Decimal")
    return value


def _require_datetime(value: object, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise SnapshotError(f"{field} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise SnapshotError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _aware_time(value: object, field: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise SnapshotError(f"Invalid timestamp for {field}: {value!r}") from exc
    else:
        raise SnapshotError(f"Unsupported timestamp type for {field}")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SnapshotError(f"{field} must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def _validate_bounds(quote: SnapshotQuote) -> None:
    if quote.day_high is not None and quote.day_low is not None:
        if quote.day_high < quote.day_low:
            raise SnapshotError("day_high must be >= day_low")
    if quote.day_open is not None:
        if quote.day_high is not None and quote.day_high < quote.day_open:
            raise SnapshotError("day_high must be >= day_open")
        if quote.day_low is not None and quote.day_low > quote.day_open:
            raise SnapshotError("day_low must be <= day_open")
    if quote.day_high is not None and quote.ltp > quote.day_high:
        raise SnapshotError("ltp must be <= day_high")
    if quote.day_low is not None and quote.ltp < quote.day_low:
        raise SnapshotError("ltp must be >= day_low")


@dataclass(frozen=True, slots=True)
class SnapshotQuote:
    """Normalized subset of a ``snap:{instrument_id}`` quote."""

    instrument_id: str
    ltp: Decimal
    prev_close: Decimal | None
    day_open: Decimal | None
    day_high: Decimal | None
    day_low: Decimal | None
    cum_volume: int | None
    exchange_ts: datetime
    received_ts: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not _INSTRUMENT_RE.fullmatch(
            self.instrument_id
        ):
            raise SnapshotError(f"Invalid instrument_id: {self.instrument_id!r}")
        _require_decimal(self.ltp, "ltp")
        for field in ("prev_close", "day_open", "day_high", "day_low"):
            value = getattr(self, field)
            if value is not None:
                _require_decimal(value, field)
        _validate_bounds(self)
        if self.cum_volume is not None:
            if (
                isinstance(self.cum_volume, bool)
                or not isinstance(self.cum_volume, int)
                or self.cum_volume < 0
            ):
                raise SnapshotError("cum_volume must be an int >= 0")
        object.__setattr__(
            self,
            "exchange_ts",
            _require_datetime(self.exchange_ts, "exchange_ts"),
        )
        if self.received_ts is not None:
            object.__setattr__(
                self,
                "received_ts",
                _require_datetime(self.received_ts, "received_ts"),
            )


def parse_snapshot_quote(raw: str | bytes | Mapping[str, object]) -> SnapshotQuote:
    """Parse one quote JSON document or mapping into ``SnapshotQuote``."""
    if isinstance(raw, (str, bytes)):
        try:
            decoded = json.loads(raw, parse_float=Decimal)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SnapshotError("Snapshot quote is not valid JSON") from exc
    else:
        decoded = raw
    if not isinstance(decoded, Mapping):
        raise SnapshotError("Snapshot quote must be an object")

    instrument_raw = decoded.get("instrument_id")
    if not isinstance(instrument_raw, str) or not instrument_raw:
        raise SnapshotError("Snapshot quote missing instrument_id")
    received_raw = decoded.get("received_ts")
    volume_raw = decoded.get("cum_volume")
    if volume_raw is not None:
        if isinstance(volume_raw, bool) or isinstance(volume_raw, float):
            raise SnapshotError("cum_volume must be int")
        try:
            volume: int | None = int(str(volume_raw))
        except ValueError as exc:
            raise SnapshotError("cum_volume must be int") from exc
    else:
        volume = None

    return SnapshotQuote(
        instrument_id=instrument_raw,
        ltp=_as_decimal(decoded.get("ltp"), "ltp"),
        prev_close=_optional_decimal(decoded.get("prev_close"), "prev_close"),
        day_open=_optional_decimal(decoded.get("day_open"), "day_open"),
        day_high=_optional_decimal(decoded.get("day_high"), "day_high"),
        day_low=_optional_decimal(decoded.get("day_low"), "day_low"),
        cum_volume=volume,
        exchange_ts=_aware_time(decoded.get("exchange_ts"), "exchange_ts"),
        received_ts=(
            _aware_time(received_raw, "received_ts")
            if received_raw is not None
            else None
        ),
    )


def parse_snapshots(
    raw_by_key: Mapping[str, str | bytes | Mapping[str, object]],
) -> tuple[SnapshotQuote, ...]:
    """Parse a mapping of Redis keys/values into unique quotes sorted by id."""
    quotes: dict[str, SnapshotQuote] = {}
    for key, raw in raw_by_key.items():
        quote = parse_snapshot_quote(raw)
        if quote.instrument_id in quotes:
            raise SnapshotError(
                f"Duplicate snapshot for {quote.instrument_id} (key {key!r})"
            )
        quotes[quote.instrument_id] = quote
    return tuple(quotes[key] for key in sorted(quotes))


async def load_snapshots(client: Any) -> tuple[SnapshotQuote, ...]:
    """Read-only scan of ``snap:*`` and HGET of each ``quote`` field."""
    keys = sorted(
        [str(key) async for key in client.scan_iter(match="snap:*")]
    )
    raw_by_key: dict[str, str] = {}
    for key in keys:
        raw = await client.hget(key, "quote")
        if raw is None:
            raise SnapshotError(f"Snapshot {key!r} is missing its quote field")
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SnapshotError(
                    f"Snapshot {key!r} quote is not valid UTF-8"
                ) from exc
        if not isinstance(raw, str):
            raise SnapshotError(f"Snapshot {key!r} quote is not text")
        raw_by_key[key] = raw
    return parse_snapshots(raw_by_key)


__all__ = [
    "SnapshotError",
    "SnapshotQuote",
    "load_snapshots",
    "parse_snapshot_quote",
    "parse_snapshots",
]
