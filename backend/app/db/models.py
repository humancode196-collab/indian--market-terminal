import datetime as dt
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Instrument(Base):
    __tablename__ = "instruments"
    instrument_id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    exchange: Mapped[str] = mapped_column(sa.Text, nullable=False)
    symbol: Mapped[str] = mapped_column(sa.Text, nullable=False)
    name: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    isin: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    sector: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    segment: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )


class ProviderInstrument(Base):
    __tablename__ = "provider_instruments"
    source: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    instrument_id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    provider_token: Mapped[str] = mapped_column(sa.Text, nullable=False)
    updated_at: Mapped[dt.datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )

    __table_args__ = (
        sa.UniqueConstraint(
            "source",
            "provider_token",
            name="uq_provider_instruments_source_token",
        ),
    )


class Watchlist(Base):
    __tablename__ = "watchlists"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )


class WatchlistItem(Base):
    __tablename__ = "watchlist_items"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    watchlist_id: Mapped[int] = mapped_column(
        sa.Integer, sa.ForeignKey("watchlists.id", ondelete="CASCADE")
    )
    instrument_id: Mapped[str] = mapped_column(
        sa.Text, sa.ForeignKey("instruments.instrument_id", ondelete="CASCADE")
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )


class Candle1m(Base):
    __tablename__ = "candles_1m"
    instrument_id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    time: Mapped[dt.datetime] = mapped_column(
        sa.DateTime(timezone=True), primary_key=True
    )
    open: Mapped[Decimal] = mapped_column(sa.Numeric(18, 4), nullable=False)
    high: Mapped[Decimal] = mapped_column(sa.Numeric(18, 4), nullable=False)
    low: Mapped[Decimal] = mapped_column(sa.Numeric(18, 4), nullable=False)
    close: Mapped[Decimal] = mapped_column(sa.Numeric(18, 4), nullable=False)
    volume: Mapped[int] = mapped_column(
        sa.BigInteger, nullable=False, server_default="0"
    )


class EodPrice(Base):
    __tablename__ = "eod_prices"
    instrument_id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    date: Mapped[dt.date] = mapped_column(sa.Date, primary_key=True)
    open: Mapped[Decimal] = mapped_column(sa.Numeric(18, 4), nullable=False)
    high: Mapped[Decimal] = mapped_column(sa.Numeric(18, 4), nullable=False)
    low: Mapped[Decimal] = mapped_column(sa.Numeric(18, 4), nullable=False)
    close: Mapped[Decimal] = mapped_column(sa.Numeric(18, 4), nullable=False)
    volume: Mapped[int] = mapped_column(
        sa.BigInteger, nullable=False, server_default="0"
    )
    delivery_qty: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    delivery_percent: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(5, 2), nullable=True
    )
    source: Mapped[str] = mapped_column(sa.Text, nullable=False)
    adjusted: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false()
    )


class CorporateAction(Base):
    __tablename__ = "corporate_actions"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    instrument_id: Mapped[str] = mapped_column(
        sa.Text, sa.ForeignKey("instruments.instrument_id", ondelete="CASCADE")
    )
    ex_date: Mapped[dt.date] = mapped_column(sa.Date, nullable=False)
    action_type: Mapped[str] = mapped_column(sa.Text, nullable=False)
    ratio: Mapped[Decimal | None] = mapped_column(sa.Numeric(18, 4), nullable=True)

    __table_args__ = (
        sa.UniqueConstraint(
            "instrument_id",
            "ex_date",
            "action_type",
            name="uq_corp_actions",
        ),
    )


class SyncLedger(Base):
    __tablename__ = "sync_ledger"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    run_type: Mapped[str] = mapped_column(sa.Text, nullable=False, index=True)
    run_at: Mapped[dt.datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(sa.Text, nullable=False)
    checksum: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    rows_affected: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)


class Fundamentals(Base):
    __tablename__ = "fundamentals"
    instrument_id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text, nullable=False)
    isin: Mapped[str] = mapped_column(sa.Text, nullable=False)
    sector: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    description: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    market_cap: Mapped[Decimal | None] = mapped_column(sa.Numeric(18, 4), nullable=True)
    pe_ttm: Mapped[Decimal | None] = mapped_column(sa.Numeric(18, 4), nullable=True)
    roe_ttm_pct: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(18, 4), nullable=True
    )
    week52_high: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(18, 4), nullable=True
    )
    week52_low: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(18, 4), nullable=True
    )
    source: Mapped[str] = mapped_column(sa.Text, nullable=False)
    as_of: Mapped[dt.datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )
    synthetic: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )


class IndexConstituents(Base):
    __tablename__ = "index_constituents"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    instrument_id: Mapped[str] = mapped_column(
        sa.Text, sa.ForeignKey("instruments.instrument_id", ondelete="CASCADE")
    )
    index_name: Mapped[str] = mapped_column(sa.Text, nullable=False)
    constituent_symbol: Mapped[str] = mapped_column(sa.Text, nullable=False)
    is_constituent: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    added_at: Mapped[dt.date | None] = mapped_column(sa.Date, nullable=True)
    removed_at: Mapped[dt.date | None] = mapped_column(sa.Date, nullable=True)
    snapshot_date: Mapped[dt.date] = mapped_column(sa.Date, nullable=False)

    __table_args__ = (
        sa.UniqueConstraint(
            "instrument_id", "index_name", "constituent_symbol", "snapshot_date"
        ),
    )


class Announcements(Base):
    __tablename__ = "announcements"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    instrument_id: Mapped[str] = mapped_column(
        sa.Text, sa.ForeignKey("instruments.instrument_id", ondelete="CASCADE")
    )
    announcement_date: Mapped[dt.date] = mapped_column(sa.Date, nullable=False)
    title: Mapped[str] = mapped_column(sa.Text, nullable=False)
    content_type: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    link: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    source: Mapped[str] = mapped_column(sa.Text, nullable=False)

    __table_args__ = (sa.Index("ix_announcements_instrument", "instrument_id"),)


class NewsFilings(Base):
    __tablename__ = "news_filings"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    headline: Mapped[str] = mapped_column(sa.Text, nullable=False)
    content_type: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    link: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    source: Mapped[str] = mapped_column(sa.Text, nullable=False)
    published_date: Mapped[dt.date] = mapped_column(sa.Date, nullable=False)
    category: Mapped[str | None] = mapped_column(sa.Text, nullable=True)

    __table_args__ = (
        sa.UniqueConstraint(
            "headline", "published_date", "source",
            name="uq_news_filings",
        ),
        sa.Index("ix_news_filings_published", "published_date"),
    )


class Shareholding(Base):
    __tablename__ = "shareholding"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    instrument_id: Mapped[str] = mapped_column(
        sa.Text, sa.ForeignKey("instruments.instrument_id", ondelete="CASCADE")
    )
    quarter: Mapped[str] = mapped_column(sa.Text, nullable=False)
    promoted_holders: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    institutional_holders: Mapped[int | None] = mapped_column(
        sa.Integer, nullable=True
    )
    public_holders: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    promoted_pct: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(5, 2), nullable=True
    )
    institutional_pct: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(5, 2), nullable=True
    )
    public_pct: Mapped[Decimal | None] = mapped_column(sa.Numeric(5, 2), nullable=True)
    as_of: Mapped[dt.date] = mapped_column(sa.Date, nullable=False)

    __table_args__ = (sa.UniqueConstraint("instrument_id", "quarter", "as_of"),)


class StatementPeriods(Base):
    __tablename__ = "statement_periods"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    instrument_id: Mapped[str] = mapped_column(
        sa.Text, sa.ForeignKey("instruments.instrument_id", ondelete="CASCADE")
    )
    period_end: Mapped[dt.date] = mapped_column(sa.Date, nullable=False)
    period_type: Mapped[str] = mapped_column(sa.Text, nullable=False)
    basis: Mapped[str] = mapped_column(sa.Text, nullable=False)
    audited: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    revenue: Mapped[Decimal | None] = mapped_column(sa.Numeric(18, 4), nullable=True)
    operating_profit: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(18, 4), nullable=True
    )
    net_profit: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(18, 4), nullable=True
    )
    diluted_eps: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(18, 4), nullable=True
    )
    total_equity: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(18, 4), nullable=True
    )
    total_debt: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(18, 4), nullable=True
    )
    as_of: Mapped[dt.date] = mapped_column(sa.Date, nullable=False)

    __table_args__ = (
        sa.UniqueConstraint(
            "instrument_id", "period_end", "period_type", "basis"
        ),
    )
