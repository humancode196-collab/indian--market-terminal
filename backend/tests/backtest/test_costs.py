"""Six-component Indian equity fill cost tests."""

from __future__ import annotations

from decimal import Decimal

import pytest

from backtest.costs import (
    CostBreakdown,
    CostSchedule,
    CostValidationError,
    compute_costs,
)


def zero_schedule(**overrides: Decimal) -> CostSchedule:
    defaults: dict[str, Decimal] = {
        "brokerage_rate": Decimal("0"),
        "brokerage_cap": Decimal("0"),
        "stt_rate": Decimal("0"),
        "exchange_txn_rate": Decimal("0"),
        "gst_rate": Decimal("0"),
        "sebi_rate": Decimal("0"),
        "stamp_duty_rate": Decimal("0"),
    }
    defaults.update(overrides)
    return CostSchedule(**defaults)


def test_default_buy_and_sell_six_components() -> None:
    buy = compute_costs("BUY", Decimal("1000"), 100)
    assert (
        buy.brokerage,
        buy.stt,
        buy.exchange_txn,
        buy.gst,
        buy.sebi,
        buy.stamp_duty,
    ) == (
        Decimal("20.00"),
        Decimal("100.00"),
        Decimal("2.97"),
        Decimal("4.13"),
        Decimal("0.10"),
        Decimal("15.00"),
    )
    assert buy.total == Decimal("142.20")
    assert [name for name, _ in buy.ledger_lines()] == [
        "brokerage",
        "stt",
        "exchange_txn",
        "gst",
        "sebi",
        "stamp_duty",
    ]
    assert sum((amount for _, amount in buy.ledger_lines()), Decimal("0")) == (
        buy.total
    )

    sell = compute_costs("SELL", Decimal("1000"), 100)
    assert sell.stamp_duty == Decimal("0.00")
    assert sell.total == Decimal("127.20")


def test_brokerage_cap_can_be_disabled() -> None:
    capped = compute_costs("BUY", Decimal("1000"), 100)
    uncapped = compute_costs(
        "BUY", Decimal("1000"), 100, CostSchedule(brokerage_cap=Decimal("0"))
    )
    assert capped.brokerage == Decimal("20.00")
    assert uncapped.brokerage == Decimal("30.00")


def test_zero_schedule_has_zero_total() -> None:
    costs = compute_costs("BUY", Decimal("250.50"), 7, zero_schedule())
    assert costs.total == Decimal("0.00")
    assert isinstance(costs, CostBreakdown)
    assert costs.ledger_lines() == (
        ("brokerage", Decimal("0.00")),
        ("stt", Decimal("0.00")),
        ("exchange_txn", Decimal("0.00")),
        ("gst", Decimal("0.00")),
        ("sebi", Decimal("0.00")),
        ("stamp_duty", Decimal("0.00")),
    )


def test_rounding_is_half_up_to_paise() -> None:
    schedule = zero_schedule(sebi_rate=Decimal("0.00005"))
    costs = compute_costs("BUY", Decimal("100"), 1, schedule)
    assert costs.sebi == Decimal("0.01")
    assert costs.total == Decimal("0.01")


def test_compute_costs_validation() -> None:
    with pytest.raises(CostValidationError, match="side"):
        compute_costs("HOLD", Decimal("100"), 1)  # type: ignore[arg-type]
    with pytest.raises(CostValidationError, match="quantity"):
        compute_costs("BUY", Decimal("100"), 0)
    with pytest.raises(CostValidationError, match="quantity"):
        compute_costs("BUY", Decimal("100"), True)  # type: ignore[arg-type]
    with pytest.raises(CostValidationError, match="price"):
        compute_costs("BUY", Decimal("0"), 1)
    with pytest.raises(CostValidationError, match="price"):
        compute_costs("BUY", 100, 1)  # type: ignore[arg-type]
    with pytest.raises(CostValidationError, match="stt_rate"):
        CostSchedule(stt_rate=Decimal("-0.01"))
