"""Deterministic, long-only delivery backtest engine with no look-ahead.

Ordering for each closed bar:
1. Execute a pending signal from the previous bar's close at this bar's open.
2. Mark the account at this bar's close.
3. Ask the strategy for a signal using history up to and including this bar.

A signal generated on the final bar never fills because there is no next bar.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from backtest.accounting import (
    AccountState,
    ClosedTrade,
    InsufficientFundsError,
    LedgerEntry,
    PositionError,
    verify_accounting,
)
from backtest.costs import CostSchedule, Side, compute_costs
from backtest.data import Bar, prepare_bars


class Strategy(Protocol):
    """Strategy callback receiving only closed history up to the current bar."""

    def on_bar(self, bar: Bar, history: Sequence[Bar]) -> Signal | None:
        """Return a signal for next-bar open execution, or None."""
        ...


@dataclass(frozen=True, slots=True)
class Signal:
    """Order request produced after a bar close for the next bar open."""

    side: Side
    quantity: int | None = None

    def __post_init__(self) -> None:
        if self.side not in ("BUY", "SELL"):
            raise ValueError(f"Unsupported side: {self.side!r}")
        if self.quantity is not None:
            if (
                isinstance(self.quantity, bool)
                or not isinstance(self.quantity, int)
                or self.quantity <= 0
            ):
                raise ValueError("Signal quantity must be a positive int")


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    initial_cash: Decimal = Decimal("100000.00")
    quantity: int = 10
    costs: CostSchedule = field(default_factory=CostSchedule)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.initial_cash, Decimal)
            or not self.initial_cash.is_finite()
            or self.initial_cash <= 0
        ):
            raise ValueError("initial_cash must be a positive finite Decimal")
        if (
            isinstance(self.quantity, bool)
            or not isinstance(self.quantity, int)
            or self.quantity <= 0
        ):
            raise ValueError("quantity must be a positive int")


@dataclass(frozen=True, slots=True)
class EquityPoint:
    timestamp: datetime
    close: Decimal
    cash: Decimal
    position_qty: int
    market_value: Decimal
    equity: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal


@dataclass(frozen=True, slots=True)
class UnfilledOrder:
    bar_time: datetime
    signal: Signal
    reason: str


@dataclass(frozen=True, slots=True)
class BacktestResult:
    instrument_id: str
    initial_cash: Decimal
    entries: tuple[LedgerEntry, ...]
    trades: tuple[ClosedTrade, ...]
    equity_curve: tuple[EquityPoint, ...]
    unfilled_orders: tuple[UnfilledOrder, ...]
    final_cash: Decimal
    final_position_qty: int
    final_equity: Decimal
    total_charges: Decimal
    realized_pnl: Decimal


def run_backtest(
    bars: Iterable[Bar],
    strategy: Strategy,
    config: BacktestConfig | None = None,
) -> BacktestResult:
    """Run a deterministic single-instrument long-only delivery backtest."""
    ordered = prepare_bars(bars)
    cfg = config or BacktestConfig()
    instrument_id = ordered[0].instrument_id
    account = AccountState(cfg.initial_cash, instrument_id)
    entries: list[LedgerEntry] = []
    curve: list[EquityPoint] = []
    unfilled: list[UnfilledOrder] = []
    pending: Signal | None = None

    for index, bar in enumerate(ordered):
        if pending is not None:
            qty = pending.quantity if pending.quantity is not None else cfg.quantity
            costs = compute_costs(pending.side, bar.open, qty, cfg.costs)
            try:
                entry = account.apply_fill(
                    bar.time,
                    side=pending.side,
                    price=bar.open,
                    quantity=qty,
                    costs=costs,
                )
            except (InsufficientFundsError, PositionError) as exc:
                unfilled.append(
                    UnfilledOrder(bar_time=bar.time, signal=pending, reason=str(exc))
                )
            else:
                entries.append(entry)
            pending = None

        curve.append(
            EquityPoint(
                timestamp=bar.time,
                close=bar.close,
                cash=account.cash,
                position_qty=account.position.quantity,
                market_value=account.market_value(bar.close),
                equity=account.equity(bar.close),
                realized_pnl=account.realized_pnl,
                unrealized_pnl=account.unrealized_pnl(bar.close),
            )
        )
        history = ordered[: index + 1]
        signal = strategy.on_bar(bar, history)
        if signal is not None:
            pending = signal

    if pending is not None:
        unfilled.append(
            UnfilledOrder(
                bar_time=ordered[-1].time,
                signal=pending,
                reason="no next bar available for T+1 open fill",
            )
        )

    verify_accounting(account)
    last = curve[-1]
    return BacktestResult(
        instrument_id=instrument_id,
        initial_cash=account.initial_cash,
        entries=tuple(entries),
        trades=tuple(account.trades),
        equity_curve=tuple(curve),
        unfilled_orders=tuple(unfilled),
        final_cash=account.cash,
        final_position_qty=account.position.quantity,
        final_equity=last.equity,
        total_charges=account.total_charges,
        realized_pnl=account.realized_pnl,
    )


__all__ = [
    "BacktestConfig",
    "BacktestResult",
    "EquityPoint",
    "Signal",
    "Strategy",
    "UnfilledOrder",
    "run_backtest",
]
