"""Closed-bar validation and read-only loaders for intraday scanners.

The scanner package is isolated from core processes. It only reads closed
5-minute candles from the ``candles_5m`` continuous aggregate and never writes
to the database or Redis.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

import sqlalchemy as sa

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

_INSTRUMENT_RE = re.compile(r"^(NSE|BSE):[A-Z0-9&-]+$")
_PRICE_FIELDS = ("open", "high", "low", "close")
_CANDLES_5M_SQL = sa.text(
    """
    SELECT instrument_id, time, open, high, low, close, volume
    FROM candles_5m
    WHERE instrument_id = :instrument_id
      AND time >= :start
      AND time <= :end
      AND time + INTERVAL '5 minutes' <= :as_of
    ORDER BY time ASC
    """
)


class UnclosedBarError(ValueError):
    """Raised when a bar bucket has not finished as of the scan time."""


def parse_decimal(value: object, field: str) -> Decimal:
    """Parse Decimal/int/str without accepting floats or booleans."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError(f"{field} must be Decimal/int/str, not {type(value).__name__}")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        try:
            result = Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal for {field}: {value!r}") from exc
    else:
        raise ValueError(f"Unsupported type for {field}: {type(value).__name__}")
    if not result.is_finite():
        raise ValueError(f"{field} must be finite")
    return result


def as_utc(value: datetime, field: str) -> datetime:
    """Validate an aware datetime and normalize it to UTC."""
    if not isinstance(value, datetime):
        raise ValueError(f"{field} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def validate_instrument_id(instrument_id: str) -> str:
    """Validate an ``EXCHANGE:SYMBOL`` instrument id."""
    if not isinstance(instrument_id, str) or not _INSTRUMENT_RE.fullmatch(
        instrument_id
    ):
        raise ValueError(f"Invalid instrument_id: {instrument_id!r}")
    return instrument_id


@dataclass(frozen=True, slots=True)
class ClosedBar:
    """One closed OHLCV bar whose timestamp is the bucket open in UTC."""

    instrument_id: str
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0
    interval_minutes: int = 5

    def __post_init__(self) -> None:
        validate_instrument_id(self.instrument_id)
        object.__setattr__(self, "time", as_utc(self.time, "time"))

        prices: dict[str, Decimal] = {}
        for field in _PRICE_FIELDS:
            value = getattr(self, field)
            if not isinstance(value, Decimal):
                raise ValueError(
                    f"{field} must be Decimal, not {type(value).__name__}"
                )
            if not value.is_finite() or value <= 0:
                raise ValueError(f"{field} must be a positive finite Decimal")
            prices[field] = value
        if prices["high"] < max(prices["open"], prices["close"]):
            raise ValueError("high must be >= open and close")
        if prices["low"] > min(prices["open"], prices["close"]):
            raise ValueError("low must be <= open and close")

        if isinstance(self.volume, bool) or not isinstance(self.volume, int):
            raise ValueError("volume must be an int")
        if self.volume < 0:
            raise ValueError("volume must be >= 0")
        if (
            isinstance(self.interval_minutes, bool)
            or not isinstance(self.interval_minutes, int)
            or self.interval_minutes <= 0
        ):
            raise ValueError("interval_minutes must be a positive int")

    @property
    def close_time(self) -> datetime:
        """Exclusive end of this bar's bucket."""
        return self.time + timedelta(minutes=self.interval_minutes)

    def is_closed_at(self, as_of: datetime) -> bool:
        """True only when the full bucket has elapsed by ``as_of``."""
        return self.close_time <= as_utc(as_of, "as_of")


def prepare_closed_bars(
    bars: Iterable[ClosedBar],
    *,
    as_of: datetime,
    interval_minutes: int = 5,
    allow_empty: bool = False,
) -> tuple[ClosedBar, ...]:
    """Validate one instrument's ascending, fully closed bar history."""
    cutoff = as_utc(as_of, "as_of")
    ordered = tuple(bars)
    if not ordered:
        if allow_empty:
            return ()
        raise ValueError("At least one bar is required")
    for bar in ordered:
        if not isinstance(bar, ClosedBar):
            raise ValueError("Only ClosedBar instances are accepted")
    instrument_id = ordered[0].instrument_id
    previous_time: datetime | None = None
    for bar in ordered:
        if bar.instrument_id != instrument_id:
            raise ValueError("All bars must belong to one instrument")
        if bar.interval_minutes != interval_minutes:
            raise ValueError(f"All bars must have interval_minutes={interval_minutes}")
        if previous_time is not None and bar.time <= previous_time:
            raise ValueError("Bars must be strictly ascending with unique timestamps")
        if not bar.is_closed_at(cutoff):
            raise UnclosedBarError(
                f"Bar at {bar.time.isoformat()} is not closed as of "
                f"{cutoff.isoformat()}"
            )
        previous_time = bar.time
    return ordered


async def load_closed_5m_bars(
    session: AsyncSession,
    instrument_id: str,
    start: datetime,
    end: datetime,
    *,
    as_of: datetime,
) -> list[ClosedBar]:
    """Read closed 5-minute bars from ``candles_5m`` up to ``as_of``."""
    validate_instrument_id(instrument_id)
    start_utc = as_utc(start, "start")
    end_utc = as_utc(end, "end")
    as_of_utc = as_utc(as_of, "as_of")
    if start_utc > end_utc:
        raise ValueError("start must be on or before end")

    result = await session.execute(
        _CANDLES_5M_SQL,
        {
            "instrument_id": instrument_id,
            "start": start_utc,
            "end": end_utc,
            "as_of": as_of_utc,
        },
    )
    bars = [
        ClosedBar(
            instrument_id=str(row.instrument_id),
            time=row.time,
            open=parse_decimal(row.open, "open"),
            high=parse_decimal(row.high, "high"),
            low=parse_decimal(row.low, "low"),
            close=parse_decimal(row.close, "close"),
            volume=int(row.volume),
            interval_minutes=5,
        )
        for row in result.all()
    ]
    if not bars:
        return []
    return list(
        prepare_closed_bars(bars, as_of=as_of_utc, interval_minutes=5)
    )


__all__ = [
    "ClosedBar",
    "UnclosedBarError",
    "as_utc",
    "load_closed_5m_bars",
    "parse_decimal",
    "prepare_closed_bars",
    "validate_instrument_id",
]
