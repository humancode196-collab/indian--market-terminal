"""Decimal accounting ledger, positions, trades, and reconciliation checks.

All cash movements are based on the six-component cost breakdown. The
recomputation helpers below intentionally replay the ledger through a separate
code path so tests can detect drift between reported and derived account state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from backtest.costs import PAISE, CostBreakdown, Side

_ZERO = Decimal("0.00")


class AccountingError(ValueError):
    """Base error for invalid accounting transitions or reconciliation."""


class InsufficientFundsError(AccountingError):
    """Buy fill would make cash negative."""


class PositionError(AccountingError):
    """Sell fill exceeds the available long position."""


def _money(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


def _ensure_aware(timestamp: datetime) -> datetime:
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise AccountingError("Fill timestamp must be timezone-aware")
    return timestamp.astimezone(timezone.utc)


@dataclass(slots=True)
class Position:
    """Long-only delivery position in a single instrument."""

    instrument_id: str
    quantity: int = 0
    cost_basis: Decimal = _ZERO
    opened_at: datetime | None = None

    @property
    def avg_cost(self) -> Decimal:
        if self.quantity == 0:
            return _ZERO
        return _money(self.cost_basis / Decimal(self.quantity))


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """Immutable record of one fill; the sole source for reconciliation."""

    sequence: int
    timestamp: datetime
    instrument_id: str
    side: Side
    quantity: int
    price: Decimal
    notional: Decimal
    costs: CostBreakdown
    cost_basis_removed: Decimal
    cash_delta: Decimal
    realized_pnl: Decimal
    cash_after: Decimal
    position_qty_after: int
    cost_basis_after: Decimal


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    """One sell closing (part of) a long position."""

    instrument_id: str
    entry_time: datetime
    exit_time: datetime
    quantity: int
    exit_price: Decimal
    cost_basis_removed: Decimal
    sell_charges: Decimal
    proceeds: Decimal
    realized_pnl: Decimal


@dataclass(frozen=True, slots=True)
class RecomputedAccount:
    """Independent ledger replay result."""

    cash: Decimal
    quantity: int
    cost_basis: Decimal
    realized_pnl: Decimal
    total_charges: Decimal


@dataclass(slots=True)
class AccountState:
    """Mutable account updated only through ``apply_fill``."""

    initial_cash: Decimal
    instrument_id: str
    cash: Decimal = field(init=False)
    position: Position = field(init=False)
    realized_pnl: Decimal = field(default=_ZERO)
    total_charges: Decimal = field(default=_ZERO)
    entries: list[LedgerEntry] = field(default_factory=list)
    trades: list[ClosedTrade] = field(default_factory=list)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.initial_cash, Decimal)
            or not self.initial_cash.is_finite()
        ):
            raise AccountingError("initial_cash must be a finite Decimal")
        if self.initial_cash <= 0:
            raise AccountingError("initial_cash must be > 0")
        self.initial_cash = _money(self.initial_cash)
        self.cash = self.initial_cash
        self.position = Position(instrument_id=self.instrument_id)

    def apply_fill(
        self,
        timestamp: datetime,
        *,
        side: Side,
        price: Decimal,
        quantity: int,
        costs: CostBreakdown,
    ) -> LedgerEntry:
        """Apply one fill, update cash/position, and append ledger/trade."""
        if side not in ("BUY", "SELL"):
            raise AccountingError(f"Unsupported side: {side!r}")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise AccountingError("quantity must be a positive int")
        if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
            raise AccountingError("price must be a positive finite Decimal")
        ts = _ensure_aware(timestamp)
        notional = _money(price * Decimal(quantity))

        if side == "BUY":
            cash_delta = -(notional + costs.total)
            if self.cash + cash_delta < 0:
                raise InsufficientFundsError("Insufficient cash for buy fill")
            if self.position.quantity == 0:
                self.position.opened_at = ts
            self.position.quantity += quantity
            self.position.cost_basis = _money(
                self.position.cost_basis + notional + costs.total
            )
            realized_pnl = _ZERO
            cost_basis_removed = _ZERO
        else:
            if quantity > self.position.quantity:
                raise PositionError("Sell quantity exceeds long position")
            old_qty = self.position.quantity
            old_basis = self.position.cost_basis
            if quantity == old_qty:
                cost_basis_removed = old_basis
            else:
                cost_basis_removed = _money(
                    old_basis * Decimal(quantity) / Decimal(old_qty)
                )
            cash_delta = _money(notional - costs.total)
            realized_pnl = _money(cash_delta - cost_basis_removed)
            entry_time = self.position.opened_at or ts
            self.trades.append(
                ClosedTrade(
                    instrument_id=self.instrument_id,
                    entry_time=entry_time,
                    exit_time=ts,
                    quantity=quantity,
                    exit_price=price,
                    cost_basis_removed=cost_basis_removed,
                    sell_charges=costs.total,
                    proceeds=notional,
                    realized_pnl=realized_pnl,
                )
            )
            self.position.quantity -= quantity
            self.position.cost_basis = _money(old_basis - cost_basis_removed)
            if self.position.quantity == 0:
                self.position.cost_basis = _ZERO
                self.position.opened_at = None
            self.realized_pnl = _money(self.realized_pnl + realized_pnl)

        self.cash = _money(self.cash + cash_delta)
        self.total_charges = _money(self.total_charges + costs.total)
        entry = LedgerEntry(
            sequence=len(self.entries) + 1,
            timestamp=ts,
            instrument_id=self.instrument_id,
            side=side,
            quantity=quantity,
            price=price,
            notional=notional,
            costs=costs,
            cost_basis_removed=cost_basis_removed,
            cash_delta=cash_delta,
            realized_pnl=realized_pnl,
            cash_after=self.cash,
            position_qty_after=self.position.quantity,
            cost_basis_after=self.position.cost_basis,
        )
        self.entries.append(entry)
        return entry

    def market_value(self, price: Decimal) -> Decimal:
        return _money(price * Decimal(self.position.quantity))

    def unrealized_pnl(self, price: Decimal) -> Decimal:
        return _money(self.market_value(price) - self.position.cost_basis)

    def equity(self, price: Decimal) -> Decimal:
        return _money(self.cash + self.market_value(price))


def recompute_account(
    initial_cash: Decimal, entries: list[LedgerEntry] | tuple[LedgerEntry, ...]
) -> RecomputedAccount:
    """Replay ledger entries independently of ``AccountState`` mutation logic."""
    cash = _money(initial_cash)
    qty = 0
    basis = _ZERO
    realized = _ZERO
    charges = _ZERO

    for entry in entries:
        component_sum = sum(
            (amount for _, amount in entry.costs.ledger_lines()),
            _ZERO,
        )
        if _money(component_sum) != entry.costs.total:
            raise AccountingError("Cost breakdown total does not equal components")
        charges = _money(charges + component_sum)
        notional = _money(entry.price * Decimal(entry.quantity))
        if entry.side == "BUY":
            delta = -(notional + component_sum)
            qty += entry.quantity
            basis = _money(basis + notional + component_sum)
            trade_pnl = _ZERO
            if entry.cost_basis_removed != _ZERO:
                raise AccountingError("Buy entry must not remove cost basis")
        else:
            if entry.quantity > qty:
                raise AccountingError("Ledger sell exceeds position")
            old_qty = qty
            old_basis = basis
            removed = (
                old_basis
                if entry.quantity == old_qty
                else _money(old_basis * Decimal(entry.quantity) / Decimal(old_qty))
            )
            if entry.cost_basis_removed != removed:
                raise AccountingError("Ledger cost-basis removal mismatch")
            delta = _money(notional - component_sum)
            trade_pnl = _money(delta - removed)
            qty -= entry.quantity
            basis = _money(old_basis - removed)
            if qty == 0:
                basis = _ZERO
            realized = _money(realized + trade_pnl)
        cash = _money(cash + delta)
        _assert_entry_consistent(
            entry,
            notional=notional,
            delta=delta,
            trade_pnl=trade_pnl,
            cash=cash,
            qty=qty,
            basis=basis,
        )

    return RecomputedAccount(
        cash=cash,
        quantity=qty,
        cost_basis=basis,
        realized_pnl=realized,
        total_charges=charges,
    )


def _assert_entry_consistent(  # noqa: PLR0913
    entry: LedgerEntry,
    *,
    notional: Decimal,
    delta: Decimal,
    trade_pnl: Decimal,
    cash: Decimal,
    qty: int,
    basis: Decimal,
) -> None:
    if entry.notional != notional:
        raise AccountingError("Ledger entry notional mismatch")
    if entry.cash_delta != delta:
        raise AccountingError("Ledger entry cash delta mismatch")
    if entry.realized_pnl != trade_pnl:
        raise AccountingError("Ledger entry realized P&L mismatch")
    if entry.cash_after != cash:
        raise AccountingError("Ledger entry cash-after mismatch")
    if entry.position_qty_after != qty or entry.cost_basis_after != basis:
        raise AccountingError("Ledger entry position mismatch")


def verify_accounting(state: AccountState) -> RecomputedAccount:
    """Raise ``AccountingError`` unless state matches independent replay."""
    recomputed = recompute_account(state.initial_cash, state.entries)
    if recomputed.cash != state.cash:
        raise AccountingError("Cash does not reconcile with ledger")
    if recomputed.quantity != state.position.quantity:
        raise AccountingError("Position quantity does not reconcile with ledger")
    if recomputed.cost_basis != state.position.cost_basis:
        raise AccountingError("Position cost basis does not reconcile with ledger")
    if recomputed.realized_pnl != state.realized_pnl:
        raise AccountingError("Realized P&L does not reconcile with ledger")
    if recomputed.total_charges != state.total_charges:
        raise AccountingError("Total charges do not reconcile with ledger")
    return recomputed


__all__ = [
    "AccountState",
    "AccountingError",
    "ClosedTrade",
    "InsufficientFundsError",
    "LedgerEntry",
    "Position",
    "PositionError",
    "RecomputedAccount",
    "recompute_account",
    "verify_accounting",
]
