"""Read-only bar loading and validation for the isolated backtest package.

This module never writes to the database and never imports core processes.
Closed daily bars come from ``eod_prices`` (default adjusted rows) and
intraday bars from the closed continuous aggregates/views.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import sqlalchemy as sa

from app.db.models import EodPrice

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

_INSTRUMENT_RE = re.compile(r"^(NSE|BSE):[A-Z0-9&-]+$")
_PRICE_FIELDS = ("open", "high", "low", "close")
_EOD_CLOSE_UTC = time(10, 0, tzinfo=timezone.utc)  # 15:30 IST close
_INTRADAY_TABLES: dict[str, str] = {
    "5m": "candles_5m",
    "15m": "candles_15m",
    "1m": "candles_1m",
}


def _as_decimal(value: object, field: str) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError(f"{field} must be Decimal/int/str, not {type(value).__name__}")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, str)):
        try:
            return Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal for {field}: {value!r}") from exc
    raise ValueError(f"Unsupported type for {field}: {type(value).__name__}")


@dataclass(frozen=True, slots=True)
class Bar:
    """One closed OHLCV bar with an aware timestamp normalised to UTC."""

    instrument_id: str
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not _INSTRUMENT_RE.fullmatch(
            self.instrument_id
        ):
            raise ValueError(f"Invalid instrument_id: {self.instrument_id!r}")
        if not isinstance(self.time, datetime):
            raise ValueError("Bar time must be a datetime")
        if self.time.tzinfo is None or self.time.utcoffset() is None:
            raise ValueError("Bar time must be timezone-aware")
        object.__setattr__(self, "time", self.time.astimezone(timezone.utc))

        prices: dict[str, Decimal] = {}
        for field in _PRICE_FIELDS:
            value = getattr(self, field)
            if not isinstance(value, Decimal):
                raise ValueError(f"{field} must be Decimal, not {type(value).__name__}")
            if not value.is_finite() or value <= 0:
                raise ValueError(f"{field} must be a positive finite Decimal")
            prices[field] = value
        if prices["high"] < max(prices["open"], prices["close"]) or prices[
            "low"
        ] > min(prices["open"], prices["close"]):
            raise ValueError("Bar high/low do not bracket open/close")
        if isinstance(self.volume, bool) or not isinstance(self.volume, int):
            raise ValueError("Bar volume must be an int")
        if self.volume < 0:
            raise ValueError("Bar volume must be >= 0")


def prepare_bars(bars: Iterable[Bar]) -> tuple[Bar, ...]:
    """Validate a single-instrument, strictly ascending closed-bar sequence."""
    ordered = tuple(bars)
    if not ordered:
        raise ValueError("At least one bar is required")
    for bar in ordered:
        if not isinstance(bar, Bar):
            raise ValueError("Only Bar instances are accepted")
    instrument_id = ordered[0].instrument_id
    previous_time: datetime | None = None
    for bar in ordered:
        if bar.instrument_id != instrument_id:
            raise ValueError("All bars must belong to one instrument")
        if previous_time is not None and bar.time <= previous_time:
            raise ValueError("Bars must be strictly ascending with unique timestamps")
        previous_time = bar.time
    return ordered


def _parse_time(raw: object) -> datetime:
    if isinstance(raw, datetime):
        parsed = raw
    elif isinstance(raw, str):
        parsed = datetime.fromisoformat(raw.strip())
    else:
        raise ValueError(f"Unsupported bar time value: {raw!r}")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Bar time must include a timezone offset")
    return parsed


def _bar_from_mapping(
    row: Mapping[str, Any], *, default_instrument: str | None = None
) -> Bar:
    instrument_raw = row.get("instrument_id", default_instrument)
    if not isinstance(instrument_raw, str) or not instrument_raw:
        raise ValueError("Bar row is missing instrument_id")
    return Bar(
        instrument_id=instrument_raw,
        time=_parse_time(row.get("time")),
        open=_as_decimal(row.get("open"), "open"),
        high=_as_decimal(row.get("high"), "high"),
        low=_as_decimal(row.get("low"), "low"),
        close=_as_decimal(row.get("close"), "close"),
        volume=int(row.get("volume", 0) or 0),
    )


def load_bars_csv(
    path: str | Path, *, instrument_id: str | None = None
) -> tuple[Bar, ...]:
    """Load validated bars from a CSV fixture file."""
    bars: list[Bar] = []
    with Path(path).open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError("CSV is missing headers")
        fields = set(reader.fieldnames)
        required = {"time", "open", "high", "low", "close"}
        if not required.issubset(fields):
            missing = sorted(required - fields)
            raise ValueError(f"CSV missing required columns: {missing}")
        if instrument_id is None and "instrument_id" not in fields:
            raise ValueError("CSV needs an instrument_id column or argument")
        bars.extend(
            _bar_from_mapping(row, default_instrument=instrument_id)
            for row in reader
        )
    return prepare_bars(bars)


def load_bars_json(path: str | Path) -> tuple[Bar, ...]:
    """Load bars from a JSON list or ``{"bars": [...]}`` document."""
    payload = json.loads(
        Path(path).read_text(encoding="utf-8"), parse_float=Decimal
    )
    if isinstance(payload, dict):
        payload = payload.get("bars")
    if not isinstance(payload, list):
        raise ValueError("JSON bars must be a list or {'bars': [...]}")
    bars: list[Bar] = []
    for row in payload:
        if not isinstance(row, Mapping):
            raise ValueError("Each JSON bar row must be an object")
        bars.append(_bar_from_mapping(row))
    return prepare_bars(bars)


async def load_eod_bars(
    session: AsyncSession,
    instrument_id: str,
    start: date,
    end: date,
    *,
    adjusted_only: bool = True,
) -> list[Bar]:
    """Read-only query of closed daily bars from ``eod_prices``."""
    if start > end:
        raise ValueError("start must be on or before end")
    stmt = sa.select(
        EodPrice.instrument_id,
        EodPrice.date,
        EodPrice.open,
        EodPrice.high,
        EodPrice.low,
        EodPrice.close,
        EodPrice.volume,
    ).where(
        EodPrice.instrument_id == instrument_id,
        EodPrice.date >= start,
        EodPrice.date <= end,
    )
    if adjusted_only:
        stmt = stmt.where(EodPrice.adjusted.is_(True))
    stmt = stmt.order_by(EodPrice.date.asc())
    result = await session.execute(stmt)
    bars = [
        Bar(
            instrument_id=str(row.instrument_id),
            time=datetime.combine(row.date, _EOD_CLOSE_UTC),
            open=_as_decimal(row.open, "open"),
            high=_as_decimal(row.high, "high"),
            low=_as_decimal(row.low, "low"),
            close=_as_decimal(row.close, "close"),
            volume=int(row.volume),
        )
        for row in result.all()
    ]
    return list(prepare_bars(bars)) if bars else []


async def load_intraday_bars(
    session: AsyncSession,
    instrument_id: str,
    start: datetime,
    end: datetime,
    *,
    interval: Literal["1m", "5m", "15m"] = "5m",
) -> list[Bar]:
    """Read-only query of closed intraday bars from an allowlisted view."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start and end must be timezone-aware")
    if start > end:
        raise ValueError("start must be on or before end")
    table = _INTRADAY_TABLES[interval]  # controlled allowlist, never user text
    sql = sa.text(
        f"""
        SELECT instrument_id, time, open, high, low, close, volume
        FROM {table}
        WHERE instrument_id = :instrument_id
          AND time >= :start
          AND time <= :end
        ORDER BY time ASC
        """  # noqa: S608
    )
    result = await session.execute(
        sql,
        {"instrument_id": instrument_id, "start": start, "end": end},
    )
    bars = [
        Bar(
            instrument_id=str(row.instrument_id),
            time=row.time,
            open=_as_decimal(row.open, "open"),
            high=_as_decimal(row.high, "high"),
            low=_as_decimal(row.low, "low"),
            close=_as_decimal(row.close, "close"),
            volume=int(row.volume),
        )
        for row in result.all()
    ]
    return list(prepare_bars(bars)) if bars else []


def bars_from_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    instrument_id: str | None = None,
) -> tuple[Bar, ...]:
    """Build validated bars from in-memory row mappings (fixture/API friendly)."""
    bars = [
        _bar_from_mapping(row, default_instrument=instrument_id)
        for row in rows
    ]
    return prepare_bars(bars)


__all__ = [
    "Bar",
    "bars_from_rows",
    "load_bars_csv",
    "load_bars_json",
    "load_eod_bars",
    "load_intraday_bars",
    "prepare_bars",
]
