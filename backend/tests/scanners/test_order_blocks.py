"""Closed-bar Order Block, FVG/displacement, and invalidation tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from scanners.bars import ClosedBar, UnclosedBarError
from scanners.order_blocks import DetectorConfig, detect_structure

BASE = datetime(2026, 12, 22, 3, 45, tzinfo=timezone.utc)


def make_bars(
    specs: list[tuple[str, str, str, str]],
) -> tuple[ClosedBar, ...]:
    return tuple(
        ClosedBar(
            instrument_id="NSE:RELIANCE",
            time=BASE + timedelta(minutes=5 * index),
            open=Decimal(open_),
            high=Decimal(high),
            low=Decimal(low),
            close=Decimal(close),
            volume=100,
        )
        for index, (open_, high, low, close) in enumerate(specs)
    )


def fixture_bars() -> tuple[ClosedBar, ...]:
    return make_bars(
        [
            ("100", "101", "99", "101"),
            ("101", "102", "100", "102"),
            ("102", "102.5", "100.5", "101"),
            ("101", "104.5", "101", "104"),
            ("104", "106", "103", "105.5"),
            ("105.5", "105.7", "104.0", "104.5"),
            ("104.5", "104.8", "102.8", "103.5"),
            ("103.5", "103.8", "102.0", "102.2"),
            ("100.48", "100.5", "99.8", "100.4"),
        ]
    )


def test_closed_bar_fixture_detects_displacement_fvg_and_order_block() -> None:
    bars = fixture_bars()
    as_of = bars[-1].close_time
    config = DetectorConfig(
        displacement_lookback=3, order_block_lookback=3
    )
    scan = detect_structure(bars, as_of=as_of, config=config)

    assert scan.instrument_id == "NSE:RELIANCE"
    assert scan.as_of == as_of
    assert len(scan.displacements) == 1
    displacement = scan.displacements[0]
    assert displacement.index == 3
    assert displacement.time == bars[3].time
    assert displacement.direction == "BULLISH"
    assert displacement.body == Decimal("3")
    assert displacement.body_to_range == Decimal("0.8571")
    assert displacement.avg_body == Decimal("1.0000")

    gaps = {gap.created_index: gap for gap in scan.fair_value_gaps}
    assert sorted(gaps) == [4, 7, 8]
    fvg = gaps[4]
    assert fvg.direction == "BULLISH"
    assert fvg.created_at == bars[4].time
    assert fvg.low == Decimal("102.5")
    assert fvg.high == Decimal("103")
    assert fvg.displacement is True
    assert fvg.mitigated_at == bars[6].time
    assert fvg.invalidated_at == bars[7].time
    assert fvg.mitigated_at != bars[4].time
    assert gaps[7].direction == "BEARISH"
    assert gaps[7].displacement is False
    assert gaps[8].direction == "BEARISH"
    assert (gaps[8].low, gaps[8].high) == (Decimal("100.5"), Decimal("102.8"))
    assert gaps[8].mitigated_at is None
    assert gaps[8].invalidated_at is None

    assert len(scan.order_blocks) == 1
    block = scan.order_blocks[0]
    assert block.direction == "BULLISH"
    assert block.origin_index == 2
    assert block.origin_time == bars[2].time
    assert block.formed_index == 3
    assert block.formed_at == bars[3].time
    assert (block.low, block.high) == (Decimal("100.5"), Decimal("102.5"))
    assert block.mitigated_at == bars[7].time
    assert block.invalidated_at == bars[8].time
    assert block.mitigated_at != bars[3].time


def test_bearish_fvg_and_order_block_mitigation_and_invalidation() -> None:
    bars = make_bars(
        [
            ("100", "101", "99", "101"),
            ("101", "102", "100", "100.5"),
            ("100.5", "100.6", "96", "96.5"),
            ("96.5", "97.0", "95.5", "95.8"),
            ("95.8", "99.5", "95.5", "99.2"),
            ("99.2", "101.5", "99.0", "101.2"),
        ]
    )
    config = DetectorConfig(
        displacement_lookback=2, order_block_lookback=2
    )
    scan = detect_structure(
        bars, as_of=bars[-1].close_time, config=config
    )

    assert [item.index for item in scan.displacements] == [2]
    assert scan.displacements[0].direction == "BEARISH"
    assert scan.displacements[0].body == Decimal("4")

    fvg = next(gap for gap in scan.fair_value_gaps if gap.created_index == 3)
    assert fvg.direction == "BEARISH"
    assert (fvg.low, fvg.high) == (Decimal("97.0"), Decimal("100.0"))
    assert fvg.displacement is True
    assert fvg.mitigated_at == bars[4].time
    assert fvg.invalidated_at == bars[5].time

    assert len(scan.order_blocks) == 1
    block = scan.order_blocks[0]
    assert block.direction == "BEARISH"
    assert block.origin_index == 0
    assert block.origin_time == bars[0].time
    assert block.formed_index == 2
    assert block.formed_at == bars[2].time
    assert (block.low, block.high) == (Decimal("99"), Decimal("101"))
    assert block.mitigated_at == bars[4].time
    assert block.invalidated_at == bars[5].time


def test_fvg_without_displacement_is_flagged_false() -> None:
    bars = make_bars(
        [
            ("98.5", "100", "98", "99.5"),
            ("99.5", "102.2", "99.4", "102"),
            ("102", "102.5", "101", "101.8"),
        ]
    )
    config = DetectorConfig(
        displacement_lookback=5, order_block_lookback=5
    )
    scan = detect_structure(
        bars, as_of=bars[-1].close_time, config=config
    )
    assert scan.displacements == ()
    assert scan.order_blocks == ()
    assert len(scan.fair_value_gaps) == 1
    fvg = scan.fair_value_gaps[0]
    assert fvg.created_index == 2
    assert fvg.direction == "BULLISH"
    assert (fvg.low, fvg.high) == (Decimal("100"), Decimal("101"))
    assert fvg.displacement is False
    assert fvg.mitigated_at is None
    assert fvg.invalidated_at is None


def test_min_body_ratio_filters_wide_range_impulse() -> None:
    bars = make_bars(
        [
            ("100", "100.6", "99.4", "100.5"),
            ("100.5", "101.1", "99.9", "101"),
            ("101", "103.5", "98.5", "102.5"),
        ]
    )
    as_of = bars[-1].close_time
    strict = detect_structure(
        bars,
        as_of=as_of,
        config=DetectorConfig(displacement_lookback=2),
    )
    assert strict.displacements == ()
    assert strict.order_blocks == ()
    assert strict.fair_value_gaps == ()

    relaxed = detect_structure(
        bars,
        as_of=as_of,
        config=DetectorConfig(
            displacement_lookback=2,
            min_body_ratio=Decimal("0.25"),
        ),
    )
    assert [item.index for item in relaxed.displacements] == [2]
    assert relaxed.displacements[0].body_to_range == Decimal("0.3000")


def test_order_block_deduplicates_same_origin_on_consecutive_displacements() -> None:
    bars = make_bars(
        [
            ("100", "101", "99", "101"),
            ("101", "102", "100", "102"),
            ("102", "102.5", "100.5", "101"),
            ("101", "104.5", "101", "104"),
            ("104", "108.5", "103.5", "108"),
        ]
    )
    scan = detect_structure(
        bars,
        as_of=bars[-1].close_time,
        config=DetectorConfig(
            displacement_lookback=3, order_block_lookback=3
        ),
    )
    assert [item.index for item in scan.displacements] == [3, 4]
    assert len(scan.order_blocks) == 1
    block = scan.order_blocks[0]
    assert block.origin_index == 2
    assert block.formed_index == 3
    assert block.formed_at == bars[3].time


def test_detect_structure_rejects_unclosed_and_bad_sequences() -> None:
    bars = fixture_bars()
    as_of = bars[-1].close_time
    with pytest.raises(UnclosedBarError, match="not closed"):
        detect_structure(bars, as_of=as_of - timedelta(seconds=1))
    with pytest.raises(ValueError, match="ascending"):
        detect_structure(
            [bars[1], bars[0], *bars[2:]], as_of=as_of
        )
    other = ClosedBar(
        instrument_id="NSE:TCS",
        time=BASE,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
    )
    with pytest.raises(ValueError, match="one instrument"):
        detect_structure([bars[0], other], as_of=as_of)
    with pytest.raises(ValueError, match="timezone-aware"):
        detect_structure(bars, as_of=datetime(2026, 12, 22, 4, 30))


def test_detect_structure_empty_and_deterministic() -> None:
    empty = detect_structure([], as_of=BASE)
    assert empty.instrument_id is None
    assert empty.as_of == BASE
    assert empty.displacements == ()
    assert empty.fair_value_gaps == ()
    assert empty.order_blocks == ()

    bars = fixture_bars()
    as_of = bars[-1].close_time
    config = DetectorConfig(
        displacement_lookback=3, order_block_lookback=3
    )
    first = detect_structure(bars, as_of=as_of, config=config)
    second = detect_structure(bars, as_of=as_of, config=config)
    assert first == second
    later = detect_structure(
        bars, as_of=as_of + timedelta(minutes=30), config=config
    )
    assert later.as_of == as_of + timedelta(minutes=30)
    assert later.displacements == first.displacements
    assert later.fair_value_gaps == first.fair_value_gaps
    assert later.order_blocks == first.order_blocks


def test_detector_config_validation() -> None:
    with pytest.raises(ValueError, match="displacement_lookback"):
        DetectorConfig(displacement_lookback=0)
    with pytest.raises(ValueError, match="order_block_lookback"):
        DetectorConfig(order_block_lookback=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="displacement_multiplier"):
        DetectorConfig(displacement_multiplier=Decimal("0"))
    with pytest.raises(ValueError, match="Decimal"):
        DetectorConfig(
            displacement_multiplier=1.5  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="min_body_ratio"):
        DetectorConfig(min_body_ratio=Decimal("0"))
    with pytest.raises(ValueError, match="min_body_ratio"):
        DetectorConfig(min_body_ratio=Decimal("1.01"))
