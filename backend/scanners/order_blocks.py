"""Closed-bar Order Block, FVG/displacement, and invalidation detection.

Only fully closed 5-minute bars are accepted. A bar bucketed at ``T`` is closed
only when ``T + 5 minutes <= as_of``; passing an unclosed bar raises
``UnclosedBarError``.

Definitions used here:
- Displacement: candle body >= multiplier x average body of the prior
  ``displacement_lookback`` bars and body/range >= ``min_body_ratio``.
- FVG: three-candle imbalance where the middle candle's direction matches the
  gap; the ``displacement`` flag records whether that middle candle was a
  displacement candle.
- Order Block: last opposite-direction candle within ``order_block_lookback``
  before a displacement candle that closes beyond the opposite candle's extreme.
- Mitigation: first later closed bar that trades into the zone.
- Invalidation: first later closed bar that closes beyond the zone's far edge.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from scanners.bars import (
    ClosedBar,
    as_utc,
    prepare_closed_bars,
)

Direction = Literal["BULLISH", "BEARISH"]
_RATIO_Q = Decimal("0.0001")
_ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class DetectorConfig:
    """Tunable detector thresholds (all defaults are deterministic)."""

    displacement_lookback: int = 10
    displacement_multiplier: Decimal = Decimal("1.5")
    min_body_ratio: Decimal = Decimal("0.6")
    order_block_lookback: int = 10

    def __post_init__(self) -> None:
        for field in ("displacement_lookback", "order_block_lookback"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{field} must be a positive int")
        multiplier = self.displacement_multiplier
        if (
            not isinstance(multiplier, Decimal)
            or not multiplier.is_finite()
            or multiplier <= 0
        ):
            raise ValueError(
                "displacement_multiplier must be a positive finite Decimal"
            )
        ratio = self.min_body_ratio
        if (
            not isinstance(ratio, Decimal)
            or not ratio.is_finite()
            or ratio <= 0
            or ratio > 1
        ):
            raise ValueError("min_body_ratio must be a Decimal in (0, 1]")


@dataclass(frozen=True, slots=True)
class Displacement:
    """A high-conviction impulse candle that passed the body thresholds."""

    index: int
    time: datetime
    direction: Direction
    body: Decimal
    body_to_range: Decimal
    avg_body: Decimal


@dataclass(frozen=True, slots=True)
class FairValueGap:
    """Three-candle imbalance zone with later mitigation/invalidation times."""

    direction: Direction
    created_index: int
    created_at: datetime
    low: Decimal
    high: Decimal
    displacement: bool
    mitigated_at: datetime | None
    invalidated_at: datetime | None


@dataclass(frozen=True, slots=True)
class OrderBlock:
    """Opposite-direction origin candle confirmed by a displacement candle."""

    direction: Direction
    origin_index: int
    origin_time: datetime
    formed_index: int
    formed_at: datetime
    low: Decimal
    high: Decimal
    mitigated_at: datetime | None
    invalidated_at: datetime | None


@dataclass(frozen=True, slots=True)
class StructureScan:
    """Deterministic detector output for one instrument at one scan time."""

    instrument_id: str | None
    as_of: datetime
    displacements: tuple[Displacement, ...]
    fair_value_gaps: tuple[FairValueGap, ...]
    order_blocks: tuple[OrderBlock, ...]


def _quantize_ratio(value: Decimal) -> Decimal:
    return value.quantize(_RATIO_Q, rounding=ROUND_HALF_UP)


def _candle_direction(bar: ClosedBar) -> Direction | None:
    if bar.close > bar.open:
        return "BULLISH"
    if bar.close < bar.open:
        return "BEARISH"
    return None


def _detect_displacements(
    ordered: tuple[ClosedBar, ...], config: DetectorConfig
) -> tuple[Displacement, ...]:
    lookback = config.displacement_lookback
    found: list[Displacement] = []
    for index in range(lookback, len(ordered)):
        direction = _candle_direction(ordered[index])
        if direction is None:
            continue
        prior = ordered[index - lookback : index]
        avg_body = sum(
            (abs(bar.close - bar.open) for bar in prior), _ZERO
        ) / Decimal(lookback)
        if avg_body <= 0:
            continue
        bar = ordered[index]
        body = abs(bar.close - bar.open)
        price_range = bar.high - bar.low
        if price_range <= 0:
            continue
        if body < config.displacement_multiplier * avg_body:
            continue
        body_to_range = body / price_range
        if body_to_range < config.min_body_ratio:
            continue
        found.append(
            Displacement(
                index=index,
                time=bar.time,
                direction=direction,
                body=body,
                body_to_range=_quantize_ratio(body_to_range),
                avg_body=_quantize_ratio(avg_body),
            )
        )
    return tuple(found)


def _track_zone(
    ordered: tuple[ClosedBar, ...],
    formed_index: int,
    direction: Direction,
    zone_low: Decimal,
    zone_high: Decimal,
) -> tuple[datetime | None, datetime | None]:
    """Find first mitigation and first close-through invalidation after forming."""
    mitigated_at: datetime | None = None
    invalidated_at: datetime | None = None
    for bar in ordered[formed_index + 1 :]:
        if direction == "BULLISH":
            if mitigated_at is None and bar.low <= zone_high:
                mitigated_at = bar.time
            if bar.close < zone_low:
                invalidated_at = bar.time
                break
        else:
            if mitigated_at is None and bar.high >= zone_low:
                mitigated_at = bar.time
            if bar.close > zone_high:
                invalidated_at = bar.time
                break
    return mitigated_at, invalidated_at


def _detect_fvgs(
    ordered: tuple[ClosedBar, ...],
    displacement_indices: set[int],
) -> tuple[FairValueGap, ...]:
    gaps: list[FairValueGap] = []
    for index in range(2, len(ordered)):
        first = ordered[index - 2]
        middle = ordered[index - 1]
        third = ordered[index]
        direction: Direction
        if middle.close > middle.open and third.low > first.high:
            direction = "BULLISH"
            zone_low, zone_high = first.high, third.low
        elif middle.close < middle.open and third.high < first.low:
            direction = "BEARISH"
            zone_low, zone_high = third.high, first.low
        else:
            continue
        mitigated_at, invalidated_at = _track_zone(
            ordered, index, direction, zone_low, zone_high
        )
        gaps.append(
            FairValueGap(
                direction=direction,
                created_index=index,
                created_at=third.time,
                low=zone_low,
                high=zone_high,
                displacement=(index - 1) in displacement_indices,
                mitigated_at=mitigated_at,
                invalidated_at=invalidated_at,
            )
        )
    return tuple(gaps)


def _detect_order_blocks(
    ordered: tuple[ClosedBar, ...],
    displacements: tuple[Displacement, ...],
    config: DetectorConfig,
) -> tuple[OrderBlock, ...]:
    blocks: list[OrderBlock] = []
    seen: set[tuple[Direction, int]] = set()
    for displacement in displacements:
        index = displacement.index
        start = max(0, index - config.order_block_lookback)
        origin: int | None = None
        for candidate in range(index - 1, start - 1, -1):
            bar = ordered[candidate]
            if displacement.direction == "BULLISH" and bar.close < bar.open:
                origin = candidate
                break
            if displacement.direction == "BEARISH" and bar.close > bar.open:
                origin = candidate
                break
        if origin is None:
            continue
        source = ordered[origin]
        confirm = ordered[index]
        if (
            displacement.direction == "BULLISH"
            and confirm.close <= source.high
        ):
            continue
        if displacement.direction == "BEARISH" and confirm.close >= source.low:
            continue
        key = (displacement.direction, origin)
        if key in seen:
            continue
        seen.add(key)
        mitigated_at, invalidated_at = _track_zone(
            ordered, index, displacement.direction, source.low, source.high
        )
        blocks.append(
            OrderBlock(
                direction=displacement.direction,
                origin_index=origin,
                origin_time=source.time,
                formed_index=index,
                formed_at=confirm.time,
                low=source.low,
                high=source.high,
                mitigated_at=mitigated_at,
                invalidated_at=invalidated_at,
            )
        )
    return tuple(blocks)


def detect_structure(
    bars: Sequence[ClosedBar],
    *,
    as_of: datetime,
    config: DetectorConfig | None = None,
) -> StructureScan:
    """Run the closed-bar detector at ``as_of`` (no look-ahead past ``as_of``)."""
    active = config or DetectorConfig()
    cutoff = as_utc(as_of, "as_of")
    ordered = prepare_closed_bars(
        bars, as_of=cutoff, interval_minutes=5, allow_empty=True
    )
    if not ordered:
        return StructureScan(
            instrument_id=None,
            as_of=cutoff,
            displacements=(),
            fair_value_gaps=(),
            order_blocks=(),
        )
    displacements = _detect_displacements(ordered, active)
    displacement_indices = {item.index for item in displacements}
    return StructureScan(
        instrument_id=ordered[0].instrument_id,
        as_of=cutoff,
        displacements=displacements,
        fair_value_gaps=_detect_fvgs(ordered, displacement_indices),
        order_blocks=_detect_order_blocks(ordered, displacements, active),
    )


__all__ = [
    "DetectorConfig",
    "Direction",
    "Displacement",
    "FairValueGap",
    "OrderBlock",
    "StructureScan",
    "detect_structure",
]
