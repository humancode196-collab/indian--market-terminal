"""Accounting ledger, position, and independent reconciliation tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backtest.accounting import (
    AccountingError,
    AccountState,
    InsufficientFundsError,
    PositionError,
    recompute_account,
    verify_accounting,
)
from backtest.costs import CostBreakdown, compute_costs

T0 = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
T1 = T0 + timedelta(days=1)
T2 = T1 + timedelta(days=1)


def buy(
    state: AccountState,
    price: str = "100",
    quantity: int = 10,
    timestamp: datetime = T0,
):
    costs = compute_costs("BUY", Decimal(price), quantity)
    return state.apply_fill(
        timestamp,
        side="BUY",
        price=Decimal(price),
        quantity=quantity,
        costs=costs,
    )


def sell(
    state: AccountState,
    price: str = "110",
    quantity: int = 4,
    timestamp: datetime = T1,
):
    costs = compute_costs("SELL", Decimal(price), quantity)
    return state.apply_fill(
        timestamp,
        side="SELL",
        price=Decimal(price),
        quantity=quantity,
        costs=costs,
    )


def test_buy_updates_cash_position_and_reconciles() -> None:
    state = AccountState(Decimal("100000.00"), "NSE:RELIANCE")
    entry = buy(state)

    assert entry.notional == Decimal("1000.00")
    assert entry.costs.total == Decimal("1.54")
    assert entry.cash_delta == Decimal("-1001.54")
    assert entry.realized_pnl == Decimal("0.00")
    assert state.cash == Decimal("98998.46")
    assert state.position.quantity == 10
    assert state.position.cost_basis == Decimal("1001.54")
    assert state.position.avg_cost == Decimal("100.15")
    assert state.position.opened_at == T0
    assert state.total_charges == Decimal("1.54")
    assert state.trades == []
    recomputed = verify_accounting(state)
    assert recomputed.cash == state.cash
    assert recomputed.quantity == 10
    assert recomputed.cost_basis == Decimal("1001.54")


def test_mark_to_market_equity_and_unrealized() -> None:
    state = AccountState(Decimal("100000.00"), "NSE:RELIANCE")
    buy(state)
    assert state.market_value(Decimal("120")) == Decimal("1200.00")
    assert state.unrealized_pnl(Decimal("120")) == Decimal("198.46")
    assert state.equity(Decimal("120")) == Decimal("100198.46")


def test_partial_and_full_sell_trades_reconcile() -> None:
    state = AccountState(Decimal("100000.00"), "NSE:RELIANCE")
    buy(state, timestamp=T0)
    first = sell(state, price="110", quantity=4, timestamp=T1)

    assert first.cost_basis_removed == Decimal("400.62")
    assert first.realized_pnl == Decimal("38.77")
    assert first.cash_delta == Decimal("439.39")
    assert state.cash == Decimal("99437.85")
    assert state.position.quantity == 6
    assert state.position.cost_basis == Decimal("600.92")
    assert state.position.opened_at == T0
    assert len(state.trades) == 1
    trade = state.trades[0]
    assert trade.entry_time == T0
    assert trade.exit_time == T1
    assert trade.quantity == 4
    assert trade.exit_price == Decimal("110")
    assert trade.cost_basis_removed == Decimal("400.62")
    assert trade.sell_charges == Decimal("0.61")
    assert trade.proceeds == Decimal("440.00")
    assert trade.realized_pnl == Decimal("38.77")
    verify_accounting(state)

    second = sell(state, price="120", quantity=6, timestamp=T2)
    assert second.cost_basis_removed == Decimal("600.92")
    assert second.realized_pnl == Decimal("118.08")
    assert state.cash == Decimal("100156.85")
    assert state.position.quantity == 0
    assert state.position.cost_basis == Decimal("0.00")
    assert state.position.opened_at is None
    assert state.realized_pnl == Decimal("156.85")
    assert state.total_charges == Decimal("3.15")
    assert len(state.trades) == 2
    assert state.trades[1].entry_time == T0
    assert state.trades[1].exit_time == T2
    assert state.cash - state.initial_cash == state.realized_pnl
    verify_accounting(state)


def test_buy_insufficient_funds_leaves_state_unchanged() -> None:
    state = AccountState(Decimal("500.00"), "NSE:RELIANCE")
    with pytest.raises(InsufficientFundsError, match="Insufficient cash"):
        buy(state)
    assert state.cash == Decimal("500.00")
    assert state.position.quantity == 0
    assert state.entries == []
    assert state.trades == []


def test_sell_more_than_position_leaves_state_unchanged() -> None:
    state = AccountState(Decimal("100000.00"), "NSE:RELIANCE")
    with pytest.raises(PositionError, match="exceeds"):
        sell(state, quantity=1)
    assert state.cash == Decimal("100000.00")
    assert state.entries == []
    buy(state)
    with pytest.raises(PositionError, match="exceeds"):
        sell(state, quantity=11)
    assert state.position.quantity == 10
    assert len(state.entries) == 1


def test_invalid_account_args_and_fill_args() -> None:
    with pytest.raises(AccountingError, match="initial_cash"):
        AccountState(Decimal("0"), "NSE:RELIANCE")
    with pytest.raises(AccountingError, match="initial_cash"):
        AccountState(Decimal("-1"), "NSE:RELIANCE")
    state = AccountState(Decimal("100000.00"), "NSE:RELIANCE")
    costs = compute_costs("BUY", Decimal("100"), 1)
    with pytest.raises(AccountingError, match="timezone-aware"):
        state.apply_fill(
            datetime(2026, 12, 22, 4, 0),
            side="BUY",
            price=Decimal("100"),
            quantity=1,
            costs=costs,
        )
    with pytest.raises(AccountingError, match="quantity"):
        state.apply_fill(
            T0,
            side="BUY",
            price=Decimal("100"),
            quantity=0,
            costs=costs,
        )
    with pytest.raises(AccountingError, match="price"):
        state.apply_fill(
            T0,
            side="BUY",
            price=Decimal("0"),
            quantity=1,
            costs=costs,
        )


def test_reconciliation_detects_tampered_ledger_entry() -> None:
    state = AccountState(Decimal("100000.00"), "NSE:RELIANCE")
    buy(state)
    tampered = replace(
        state.entries[0],
        cash_delta=state.entries[0].cash_delta + Decimal("1.00"),
    )
    state.entries[0] = tampered
    with pytest.raises(AccountingError, match="cash delta"):
        verify_accounting(state)


def test_reconciliation_detects_bad_cost_total() -> None:
    state = AccountState(Decimal("100000.00"), "NSE:RELIANCE")
    costs = CostBreakdown(
        brokerage=Decimal("1.00"),
        stt=Decimal("1.00"),
        exchange_txn=Decimal("0.00"),
        gst=Decimal("0.00"),
        sebi=Decimal("0.00"),
        stamp_duty=Decimal("0.00"),
        total=Decimal("3.00"),
    )
    with pytest.raises(AccountingError, match="Cost breakdown"):
        recompute_account(
            state.initial_cash,
            [
                state.apply_fill(
                    T0,
                    side="BUY",
                    price=Decimal("100"),
                    quantity=1,
                    costs=costs,
                )
            ],
        )
