"""Indian equity six-component fill cost ledger using Decimal arithmetic.

Components: brokerage, STT, exchange transaction charges, GST, SEBI charges,
and stamp duty. All rates and defaults are configurable assumptions and are not
presented as live statutory rates.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

Side = Literal["BUY", "SELL"]
PAISE = Decimal("0.01")
_ZERO = Decimal("0")


class CostValidationError(ValueError):
    """Raised for invalid cost inputs or negative rates."""


def _money(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


def _non_negative(value: object, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal):
        raise CostValidationError(f"{field} must be a Decimal")
    if not value.is_finite() or value < 0:
        raise CostValidationError(f"{field} must be finite and >= 0")
    return value


@dataclass(frozen=True, slots=True)
class CostSchedule:
    """Configurable delivery-equity cost schedule.

    Defaults are illustrative configurable assumptions:
    - brokerage: 0.03% of turnover, capped at ₹20 per order
    - STT (delivery): 0.1% on both buy and sell
    - exchange transaction charges: 0.00297% of turnover
    - GST: 18% on brokerage + exchange charges
    - SEBI charges: 0.0001% (₹10 per crore) of turnover
    - stamp duty: 0.015% on buy side only
    """

    brokerage_rate: Decimal = Decimal("0.0003")
    brokerage_cap: Decimal = Decimal("20")
    stt_rate: Decimal = Decimal("0.001")
    exchange_txn_rate: Decimal = Decimal("0.0000297")
    gst_rate: Decimal = Decimal("0.18")
    sebi_rate: Decimal = Decimal("0.000001")
    stamp_duty_rate: Decimal = Decimal("0.00015")

    def __post_init__(self) -> None:
        _non_negative(self.brokerage_rate, "brokerage_rate")
        _non_negative(self.brokerage_cap, "brokerage_cap")
        _non_negative(self.stt_rate, "stt_rate")
        _non_negative(self.exchange_txn_rate, "exchange_txn_rate")
        _non_negative(self.gst_rate, "gst_rate")
        _non_negative(self.sebi_rate, "sebi_rate")
        _non_negative(self.stamp_duty_rate, "stamp_duty_rate")


@dataclass(frozen=True, slots=True)
class CostBreakdown:
    """Per-fill charges, each rounded to paise, with a summed total."""

    brokerage: Decimal
    stt: Decimal
    exchange_txn: Decimal
    gst: Decimal
    sebi: Decimal
    stamp_duty: Decimal
    total: Decimal

    def ledger_lines(self) -> tuple[tuple[str, Decimal], ...]:
        """Ordered six-component ledger lines."""
        return (
            ("brokerage", self.brokerage),
            ("stt", self.stt),
            ("exchange_txn", self.exchange_txn),
            ("gst", self.gst),
            ("sebi", self.sebi),
            ("stamp_duty", self.stamp_duty),
        )


def compute_costs(
    side: Side,
    price: Decimal,
    quantity: int,
    schedule: CostSchedule | None = None,
) -> CostBreakdown:
    """Compute six-component Indian equity delivery costs for one fill."""
    if side not in ("BUY", "SELL"):
        raise CostValidationError(f"Unsupported side: {side!r}")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise CostValidationError("quantity must be a positive int")
    _non_negative(price, "price")
    if price == 0:
        raise CostValidationError("price must be > 0")
    active = schedule or CostSchedule()

    turnover = _money(price * Decimal(quantity))
    raw_brokerage = turnover * active.brokerage_rate
    if active.brokerage_cap > 0:
        raw_brokerage = min(raw_brokerage, active.brokerage_cap)
    brokerage = _money(raw_brokerage)
    stt = _money(turnover * active.stt_rate)
    exchange_txn = _money(turnover * active.exchange_txn_rate)
    gst = _money((brokerage + exchange_txn) * active.gst_rate)
    sebi = _money(turnover * active.sebi_rate)
    stamp_duty = (
        _money(turnover * active.stamp_duty_rate)
        if side == "BUY"
        else _ZERO.quantize(PAISE)
    )
    total = _money(brokerage + stt + exchange_txn + gst + sebi + stamp_duty)
    return CostBreakdown(
        brokerage=brokerage,
        stt=stt,
        exchange_txn=exchange_txn,
        gst=gst,
        sebi=sebi,
        stamp_duty=stamp_duty,
        total=total,
    )


__all__ = [
    "PAISE",
    "CostBreakdown",
    "CostSchedule",
    "CostValidationError",
    "Side",
    "compute_costs",
]
