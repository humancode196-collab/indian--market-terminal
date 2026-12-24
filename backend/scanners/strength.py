"""Strength Board scoring from snapshots and closed daily range history.

Score formula: ``|ltp - day_open| / avg_daily_range_50d``, zeroed when the
dominant side is not strictly greater than ``dominance_multiple`` (default 2)
times the opposite side.

The dominant side is the move from day open to LTP. The opposite side is the
adverse excursion from day open to the day's extreme on the other side. A stock
that dipped far below its open before recovering has a large opposite side, so
its score is zeroed even if LTP is now above open.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Literal

import sqlalchemy as sa

from scanners.bars import parse_decimal, validate_instrument_id
from scanners.snapshots import SnapshotQuote

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

Bias = Literal["BULLISH", "BEARISH", "NEUTRAL"]

_RANGE_Q = Decimal("0.0001")
_SCORE_Q = Decimal("0.0001")
_ZERO_SCORE = Decimal("0.0000")

_DAILY_BARS_ADJUSTED_SQL = sa.text(
    """
    SELECT date, high, low
    FROM eod_prices
    WHERE instrument_id = :instrument_id
      AND date < :trade_date
      AND adjusted IS TRUE
    ORDER BY date DESC
    LIMIT :lookback
    """
)
_DAILY_BARS_ALL_SQL = sa.text(
    """
    SELECT date, high, low
    FROM eod_prices
    WHERE instrument_id = :instrument_id
      AND date < :trade_date
    ORDER BY date DESC
    LIMIT :lookback
    """
)


def _as_date(value: object, field: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{field} must be a date")
    return value


def _validate_positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive int")
    return value


def _validate_multiple(value: Decimal) -> Decimal:
    if (
        isinstance(value, bool)
        or not isinstance(value, Decimal)
        or not value.is_finite()
        or value <= 0
    ):
        raise ValueError("dominance_multiple must be a positive finite Decimal")
    return value


@dataclass(frozen=True, slots=True)
class DailyBar:
    """Closed daily high/low used for the 50-day average range."""

    trade_date: date
    high: Decimal
    low: Decimal

    def __post_init__(self) -> None:
        _as_date(self.trade_date, "trade_date")
        for field in ("high", "low"):
            value = getattr(self, field)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{field} must be a positive finite Decimal")
        if self.high < self.low:
            raise ValueError("high must be >= low")


@dataclass(frozen=True, slots=True)
class StrengthScore:
    """Unranked Strength Board score for one snapshot quote."""

    instrument_id: str
    bias: Bias
    ltp: Decimal
    day_open: Decimal
    dominant_move: Decimal
    opposite_move: Decimal
    dominance_ok: bool
    avg_daily_range_50d: Decimal
    score: Decimal


@dataclass(frozen=True, slots=True)
class StrengthRow:
    """Ranked Strength Board row (rank 1 is the strongest score)."""

    rank: int
    instrument_id: str
    bias: Bias
    ltp: Decimal
    day_open: Decimal
    dominant_move: Decimal
    opposite_move: Decimal
    dominance_ok: bool
    avg_daily_range_50d: Decimal
    score: Decimal


def _validate_daily_bars(bars: Sequence[DailyBar]) -> None:
    previous: date | None = None
    for bar in bars:
        if not isinstance(bar, DailyBar):
            raise ValueError("Only DailyBar instances are accepted")
        if previous is not None and bar.trade_date <= previous:
            raise ValueError("Daily bars must be strictly ascending with unique dates")
        previous = bar.trade_date


def average_daily_range_50d(
    bars: Sequence[DailyBar], *, lookback: int = 50
) -> Decimal | None:
    """Mean ``high - low`` over the last ``lookback`` closed daily bars.

    Returns ``None`` when fewer than ``lookback`` bars are available.
    """
    _validate_positive_int(lookback, "lookback")
    _validate_daily_bars(bars)
    if len(bars) < lookback:
        return None
    window = bars[-lookback:]
    total = sum((bar.high - bar.low for bar in window), Decimal("0"))
    return (total / Decimal(lookback)).quantize(_RANGE_Q, rounding=ROUND_HALF_UP)


async def load_daily_bars_before(
    session: AsyncSession,
    instrument_id: str,
    trade_date: date,
    *,
    lookback: int = 50,
    adjusted_only: bool = True,
) -> list[DailyBar]:
    """Read the last ``lookback`` closed daily bars strictly before a date."""
    validate_instrument_id(instrument_id)
    _as_date(trade_date, "trade_date")
    _validate_positive_int(lookback, "lookback")
    stmt = _DAILY_BARS_ADJUSTED_SQL if adjusted_only else _DAILY_BARS_ALL_SQL
    result = await session.execute(
        stmt,
        {
            "instrument_id": instrument_id,
            "trade_date": trade_date,
            "lookback": lookback,
        },
    )
    rows = list(result.all())
    bars = [
        DailyBar(
            trade_date=_as_date(row.date, "date"),
            high=parse_decimal(row.high, "high"),
            low=parse_decimal(row.low, "low"),
        )
        for row in reversed(rows)
    ]
    _validate_daily_bars(bars)
    return bars


def compute_strength(
    quote: SnapshotQuote,
    avg_daily_range_50d: Decimal | None,
    *,
    dominance_multiple: Decimal = Decimal("2"),
) -> StrengthScore | None:
    """Compute one Strength Board score, or ``None`` when inputs are missing."""
    multiple = _validate_multiple(dominance_multiple)
    if not isinstance(quote, SnapshotQuote):
        raise ValueError("quote must be a SnapshotQuote")
    if avg_daily_range_50d is None:
        return None
    if (
        not isinstance(avg_daily_range_50d, Decimal)
        or not avg_daily_range_50d.is_finite()
    ):
        raise ValueError("avg_daily_range_50d must be a finite Decimal")
    if avg_daily_range_50d <= 0 or quote.day_open is None:
        return None

    day_open = quote.day_open
    ltp = quote.ltp
    bias: Bias
    if ltp > day_open:
        if quote.day_low is None:
            return None
        bias = "BULLISH"
        dominant = ltp - day_open
        opposite = day_open - quote.day_low
    elif ltp < day_open:
        if quote.day_high is None:
            return None
        bias = "BEARISH"
        dominant = day_open - ltp
        opposite = quote.day_high - day_open
    else:
        bias = "NEUTRAL"
        dominant = Decimal("0")
        opposite = Decimal("0")

    dominance_ok = dominant > 0 and dominant > multiple * opposite
    score = (
        (dominant / avg_daily_range_50d).quantize(
            _SCORE_Q, rounding=ROUND_HALF_UP
        )
        if dominance_ok
        else _ZERO_SCORE
    )
    return StrengthScore(
        instrument_id=quote.instrument_id,
        bias=bias,
        ltp=ltp,
        day_open=day_open,
        dominant_move=dominant,
        opposite_move=opposite,
        dominance_ok=dominance_ok,
        avg_daily_range_50d=avg_daily_range_50d,
        score=score,
    )


def build_strength_board(
    quotes: Iterable[SnapshotQuote],
    ranges: Mapping[str, Sequence[DailyBar]],
    *,
    dominance_multiple: Decimal = Decimal("2"),
) -> tuple[StrengthRow, ...]:
    """Rank all scoreable quotes by score descending, then instrument id."""
    multiple = _validate_multiple(dominance_multiple)
    scores: list[StrengthScore] = []
    seen: set[str] = set()
    for quote in quotes:
        if not isinstance(quote, SnapshotQuote):
            raise ValueError("Only SnapshotQuote instances are accepted")
        if quote.instrument_id in seen:
            raise ValueError(f"Duplicate quote for {quote.instrument_id}")
        seen.add(quote.instrument_id)
        days = ranges.get(quote.instrument_id)
        if not days:
            continue
        avg_range = average_daily_range_50d(days)
        score = compute_strength(
            quote, avg_range, dominance_multiple=multiple
        )
        if score is not None:
            scores.append(score)

    scores.sort(key=lambda item: (-item.score, item.instrument_id))
    return tuple(
        StrengthRow(
            rank=rank,
            instrument_id=item.instrument_id,
            bias=item.bias,
            ltp=item.ltp,
            day_open=item.day_open,
            dominant_move=item.dominant_move,
            opposite_move=item.opposite_move,
            dominance_ok=item.dominance_ok,
            avg_daily_range_50d=item.avg_daily_range_50d,
            score=item.score,
        )
        for rank, item in enumerate(scores, start=1)
    )


__all__ = [
    "Bias",
    "DailyBar",
    "StrengthRow",
    "StrengthScore",
    "average_daily_range_50d",
    "build_strength_board",
    "compute_strength",
    "load_daily_bars_before",
]
