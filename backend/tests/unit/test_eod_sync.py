"""Off-hours EOD sync tests: parsing, guards, ledger, and idempotent upserts."""

from __future__ import annotations

import ast
import asyncio
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.calendar import IST
from app.core.settings import ModeIsolationError, Settings
from app.db.models import (
    Announcements,
    Base,
    Candle1m,
    CorporateAction,
    EodPrice,
    IndexConstituents,
    Instrument,
    Shareholding,
    StatementPeriods,
    SyncLedger,
)
from scripts import eod_sync
from scripts.eod_sync import (
    EodSyncError,
    NewsFilingsRecord,
    _news_filings_checksum,
    normalize_announcements,
    normalize_corporate_actions,
    normalize_index_constituents,
    normalize_news_filings,
    normalize_shareholding,
    normalize_statement_periods,
    parse_bhavcopy_csv,
    parse_corporate_action,
    parse_delivery_csv,
    run_corporate_actions,
    run_eod_prices,
    run_fundamentals,
    run_index_constituents,
    run_news_filings,
    verify_ledger,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = BACKEND_ROOT / "app"
EOD_DIR = BACKEND_ROOT / "scripts" / "eod_sync"

UDIFF_HEADER = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,"
    "XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,"
    "LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,"
    "ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,"
    "NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4"
)


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _udiff_csv(rows: list[str]) -> str:
    return "\n".join([UDIFF_HEADER, *rows]) + "\n"


def _udiff_row(
    symbol: str,
    series: str,
    open_: str,
    high: str,
    low: str,
    close: str,
    volume: str,
) -> str:
    # Minimal populated columns plus enough empty fields to reach TtlTradgVol.
    fields = [
        "2026-12-24",
        "2026-12-24",
        "CM",
        "NSE",
        "STK",
        "1",
        "INE000000001",
        symbol,
        series,
        "",
        "",
        "",
        "",
        "Test Ltd",
        open_,
        high,
        low,
        close,
        close,
        close,
        "",
        "",
        "",
        "",
        volume,
    ]
    return ",".join(fields)


def _delivery_csv(rows: list[str]) -> str:
    return "\n".join(
        [
            " SYMBOL, SERIES, DATE1, PREV_CLOSE, DELIV_QTY, DELIV_PER",
            *rows,
        ]
    ) + "\n"


class FakeCalendar:
    def __init__(self, trading_days: set[date]) -> None:
        self.trading_days = trading_days

    def is_trading_day(self, day: date) -> bool:
        return day in self.trading_days


class FakeNseClient:
    def __init__(
        self,
        *,
        bhav: Path | None = None,
        delivery: Path | None = None,
        delivery_unavailable: bool = False,
        actions: list[dict[str, Any]] | None = None,
        legacy_filings: dict[str, list[dict[str, Any]]] | None = None,
        xbrl_filings: dict[str, list[dict[str, Any]]] | None = None,
        comparison: dict[str, list[dict[str, Any]]] | None = None,
        shareholding: dict[str, list[dict[str, Any]]] | None = None,
        announcements: list[dict[str, Any]] | None = None,
        failing_results_symbols: set[str] | None = None,
        index_constituents_payload: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self.bhav = bhav
        self.delivery = delivery
        self.delivery_unavailable = delivery_unavailable
        self.actions_payload = actions or []
        self.price_calls: list[date] = []
        self.action_calls: list[tuple[str, date | None, date | None]] = []
        self.legacy_filings = legacy_filings or {}
        self.xbrl_filings = xbrl_filings or {}
        self.comparison = comparison or {}
        self.shareholding_payload = shareholding or {}
        self.announcements_payload = announcements or []
        self.index_constituents_payload = index_constituents_payload or {}
        self.failing_results_symbols = failing_results_symbols or set()
        self.fundamental_calls: list[tuple[str, str]] = []
        self.announcement_calls: list[tuple[str, date | None, date | None]] = []
        self.index_calls: list[str] = []

    def equity_bhavcopy(self, trade_date: date, folder: Path | None = None) -> Path:
        assert folder is not None
        self.price_calls.append(trade_date)
        assert self.bhav is not None
        return self.bhav

    def delivery_bhavcopy(self, trade_date: date, folder: Path | None = None) -> Path:
        assert folder is not None
        if self.delivery_unavailable:
            unavailable = type("NSEFileUnavailableError", (Exception,), {})
            raise unavailable(f"404 for {trade_date}")
        assert self.delivery is not None
        return self.delivery

    def actions(
        self,
        *,
        segment: str = "equities",
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[dict[str, Any]]:
        self.action_calls.append((segment, from_date, to_date))
        return self.actions_payload

    def financial_results(
        self,
        *,
        segment: str = "equities",
        period: str = "quarterly",
        symbol: str | None = None,
    ) -> list[dict[str, Any]]:
        assert segment == "equities"
        assert period == "quarterly"
        assert symbol is not None
        self.fundamental_calls.append(("financial_results", symbol))
        if symbol in self.failing_results_symbols:
            raise RuntimeError(f"results unavailable for {symbol}")
        return self.legacy_filings.get(symbol, [])

    def financial_results_with_xbrl(
        self,
        *,
        symbol: str | None = None,
        index: str = "equities",
    ) -> dict[str, Any]:
        assert index == "equities"
        assert symbol is not None
        self.fundamental_calls.append(("financial_results_with_xbrl", symbol))
        rows = self.xbrl_filings.get(symbol, [])
        return {"data": rows, "size": 20, "page": 1, "totalCount": len(rows)}

    def results_comparison(self, symbol: str) -> dict[str, Any]:
        self.fundamental_calls.append(("results_comparison", symbol))
        return {"resCmpData": self.comparison.get(symbol, [])}

    def shareholding(
        self, symbol: str, index: str = "equities"
    ) -> list[dict[str, Any]]:
        assert index == "equities"
        self.fundamental_calls.append(("shareholding", symbol))
        return self.shareholding_payload.get(symbol, [])

    def announcements(
        self,
        *,
        index: str = "equities",
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[dict[str, Any]]:
        self.announcement_calls.append((index, from_date, to_date))
        return self.announcements_payload

    def list_equity_stocks_by_index(
        self, index: str = "nifty 50"
    ) -> dict[str, Any]:
        self.index_calls.append(index)
        return {"data": self.index_constituents_payload.get(index, [])}


def _new_sqlite_factory(
    tmp_path: Path,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    url = f"sqlite+aiosqlite:///{tmp_path.joinpath('eod_test.db').as_posix()}"
    engine = create_async_engine(url, poolclass=NullPool)

    async def create_schema() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(create_schema())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


def _seed_instruments(
    factory: async_sessionmaker[AsyncSession], instrument_ids: list[str]
) -> None:
    async def seed() -> None:
        async with factory() as session:
            for instrument_id in instrument_ids:
                exchange, symbol = instrument_id.split(":", 1)
                session.add(
                    Instrument(
                        instrument_id=instrument_id,
                        exchange=exchange,
                        symbol=symbol,
                        name=f"{symbol} Ltd",
                        isin=f"INE{symbol[:6].ljust(9, '0')}1",
                        active=True,
                    )
                )
            await session.commit()

    asyncio.run(seed())


def _db_state(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    async def read() -> dict[str, Any]:
        async with factory() as session:
            prices = list(
                (
                    await session.execute(
                        select(EodPrice).order_by(EodPrice.instrument_id)
                    )
                )
                .scalars()
                .all()
            )
            actions = list(
                (
                    await session.execute(
                        select(CorporateAction).order_by(
                            CorporateAction.instrument_id,
                            CorporateAction.action_type,
                        )
                    )
                )
                .scalars()
                .all()
            )
            ledger = list(
                (await session.execute(select(SyncLedger).order_by(SyncLedger.id)))
                .scalars()
                .all()
            )
            candle_count = await session.scalar(
                select(func.count()).select_from(Candle1m)
            )
            return {
                "prices": [
                    {
                        "instrument_id": row.instrument_id,
                        "date": row.date,
                        "open": row.open,
                        "close": row.close,
                        "volume": row.volume,
                        "delivery_qty": row.delivery_qty,
                        "delivery_percent": row.delivery_percent,
                        "source": row.source,
                        "adjusted": row.adjusted,
                    }
                    for row in prices
                ],
                "actions": [
                    {
                        "instrument_id": row.instrument_id,
                        "ex_date": row.ex_date,
                        "action_type": row.action_type,
                        "ratio": row.ratio,
                    }
                    for row in actions
                ],
                "ledger": [
                    {
                        "run_type": row.run_type,
                        "status": row.status,
                        "checksum": row.checksum,
                        "rows_affected": row.rows_affected,
                    }
                    for row in ledger
                ],
                "candles": candle_count,
            }

    return asyncio.run(read())


def _fundamentals_db_state(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    async def read() -> dict[str, Any]:
        async with factory() as session:
            periods = list(
                (
                    await session.execute(
                        select(StatementPeriods).order_by(
                            StatementPeriods.instrument_id,
                            StatementPeriods.period_end,
                            StatementPeriods.basis,
                        )
                    )
                )
                .scalars()
                .all()
            )
            shares = list(
                (
                    await session.execute(
                        select(Shareholding).order_by(
                            Shareholding.instrument_id,
                            Shareholding.as_of,
                        )
                    )
                )
                .scalars()
                .all()
            )
            announcements = list(
                (
                    await session.execute(
                        select(Announcements).order_by(
                            Announcements.instrument_id,
                            Announcements.announcement_date,
                            Announcements.title,
                        )
                    )
                )
                .scalars()
                .all()
            )
            ledger = list(
                (await session.execute(select(SyncLedger).order_by(SyncLedger.id)))
                .scalars()
                .all()
            )
            return {
                "periods": [
                    {
                        "instrument_id": row.instrument_id,
                        "period_end": row.period_end,
                        "period_type": row.period_type,
                        "basis": row.basis,
                        "audited": row.audited,
                        "revenue": row.revenue,
                        "operating_profit": row.operating_profit,
                        "net_profit": row.net_profit,
                        "diluted_eps": row.diluted_eps,
                        "total_equity": row.total_equity,
                        "total_debt": row.total_debt,
                        "as_of": row.as_of,
                    }
                    for row in periods
                ],
                "shareholding": [
                    {
                        "instrument_id": row.instrument_id,
                        "quarter": row.quarter,
                        "promoted_holders": row.promoted_holders,
                        "institutional_holders": row.institutional_holders,
                        "public_holders": row.public_holders,
                        "promoted_pct": row.promoted_pct,
                        "institutional_pct": row.institutional_pct,
                        "public_pct": row.public_pct,
                        "as_of": row.as_of,
                    }
                    for row in shares
                ],
                "announcements": [
                    {
                        "instrument_id": row.instrument_id,
                        "announcement_date": row.announcement_date,
                        "title": row.title,
                        "content_type": row.content_type,
                        "link": row.link,
                        "source": row.source,
                    }
                    for row in announcements
                ],
                "ledger": [
                    {
                        "run_type": row.run_type,
                        "status": row.status,
                        "checksum": row.checksum,
                        "rows_affected": row.rows_affected,
                    }
                    for row in ledger
                ],
            }

    return asyncio.run(read())


def _index_constituents_db_state(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    async def read() -> dict[str, Any]:
        async with factory() as session:
            rows = list(
                (
                    await session.execute(
                        select(IndexConstituents).order_by(
                            IndexConstituents.index_name,
                            IndexConstituents.constituent_symbol,
                        )
                    )
                )
                .scalars()
                .all()
            )
            ledger = list(
                (await session.execute(select(SyncLedger).order_by(SyncLedger.id)))
                .scalars()
                .all()
            )
            return {
                "constituents": [
                    {
                        "instrument_id": row.instrument_id,
                        "index_name": row.index_name,
                        "constituent_symbol": row.constituent_symbol,
                        "is_constituent": row.is_constituent,
                        "added_at": row.added_at,
                        "removed_at": row.removed_at,
                        "snapshot_date": row.snapshot_date,
                    }
                    for row in rows
                ],
                "ledger": [
                    {
                        "run_type": row.run_type,
                        "status": row.status,
                        "checksum": row.checksum,
                        "rows_affected": row.rows_affected,
                    }
                    for row in ledger
                ],
            }

    return asyncio.run(read())


# ---------------------------------------------------------------------------
# Parsing


def test_parse_udiff_bhavcopy_and_delivery_use_decimal_and_eq_only() -> None:
    bhav = _udiff_csv(
        [
            _udiff_row(
                "RELIANCE", "EQ", "2500.00", "2520.50", "2490.25", "2510.75", "123456"
            ),
            _udiff_row("TCS", "EQ", "3800", "3810", "3790", "3805", "50000"),
            _udiff_row("BEONE", "BE", "10", "11", "9", "10", "100"),
            _udiff_row("GSEC", "GS", "100", "101", "99", "100.5", "10"),
        ]
    )
    delivery = parse_delivery_csv(
        _delivery_csv(
            [
                "RELIANCE, EQ, 24-Dec-2026, 2495.00, 80000, 64.80",
                "TCS, EQ, 24-Dec-2026, 3790.00, -, -",
            ]
        )
    )
    records = parse_bhavcopy_csv(bhav, date(2026, 12, 24), delivery)
    assert [r.instrument_id for r in records] == ["NSE:RELIANCE", "NSE:TCS"]
    reliance = records[0]
    assert reliance.date == date(2026, 12, 24)
    assert reliance.open == Decimal("2500.00")
    assert reliance.high == Decimal("2520.50")
    assert reliance.low == Decimal("2490.25")
    assert reliance.close == Decimal("2510.75")
    assert reliance.volume == 123456
    assert reliance.delivery_qty == 80000
    assert reliance.delivery_percent == Decimal("64.80")
    assert reliance.source == "nse"
    assert reliance.adjusted is False
    assert records[1].delivery_qty is None
    assert records[1].delivery_percent is None


def test_parse_legacy_bhavcopy_format() -> None:
    legacy = (
        "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,TOTTRDQTY\n"
        "INFY,EQ,1500.00,1525.00,1490.00,1520.00,70000\n"
    )
    records = parse_bhavcopy_csv(legacy, datetime(2026, 12, 24, 17, 0))
    assert len(records) == 1
    assert records[0].instrument_id == "NSE:INFY"
    assert records[0].close == Decimal("1520.00")
    assert records[0].volume == 70000
    assert records[0].delivery_qty is None


def test_parse_bhavcopy_rejects_unknown_format_and_skips_bad_rows() -> None:
    with pytest.raises(EodSyncError, match="unrecognised"):
        parse_bhavcopy_csv("A,B\n1,2\n", date(2026, 12, 24))
    bad = _udiff_csv(
        [
            _udiff_row("GOOD", "EQ", "10", "11", "9", "10.5", "100"),
            _udiff_row("BADPX", "EQ", "", "11", "9", "10.5", "100"),
            _udiff_row("BADVOL", "EQ", "10", "11", "9", "10.5", "-5"),
        ]
    )
    records = parse_bhavcopy_csv(bad, date(2026, 12, 24))
    assert [r.instrument_id for r in records] == ["NSE:GOOD"]


def test_parse_corporate_actions_maps_supported_types_and_ratios() -> None:
    bonus = parse_corporate_action(
        {
            "symbol": "RELIANCE",
            "series": "EQ",
            "subject": "Bonus 2:1",
            "exDate": "17-Oct-2023",
        }
    )
    split = parse_corporate_action(
        {
            "symbol": "TCS",
            "series": "EQ",
            "subject": (
                "Face Value Split (Sub-Division) - From Rs 10/- Per Share "
                "To Re 1/- Per Share"
            ),
            "exDate": "08-Jan-2027",
        }
    )
    dividend = parse_corporate_action(
        {
            "symbol": "INFY",
            "series": "EQ",
            "subject": "Interim Dividend - Rs 8.50 Per Share",
            "exDate": "29-Dec-2026",
        }
    )
    interest = parse_corporate_action(
        {
            "symbol": "83GS2042",
            "series": "GS",
            "subject": "Interest Payment",
            "exDate": "29-Dec-2026",
        }
    )
    rights = parse_corporate_action(
        {
            "symbol": "ABC",
            "series": "EQ",
            "subject": "Rights Issue",
            "exDate": "29-Dec-2026",
        }
    )
    bad_date = parse_corporate_action(
        {
            "symbol": "ABC",
            "series": "EQ",
            "subject": "Bonus 1:1",
            "exDate": "-",
        }
    )
    assert bonus is not None
    assert (bonus.instrument_id, bonus.action_type, bonus.ratio) == (
        "NSE:RELIANCE",
        "bonus",
        Decimal("3"),
    )
    assert split is not None
    assert (split.action_type, split.ratio, split.ex_date) == (
        "split",
        Decimal("10"),
        date(2027, 1, 8),
    )
    assert dividend is not None
    assert (dividend.action_type, dividend.ratio) == ("dividend", Decimal("8.50"))
    assert interest is None
    assert rights is None
    assert bad_date is None


def test_normalize_actions_filters_unknown_and_dedupes_last() -> None:
    raw = [
        {
            "symbol": "RELIANCE",
            "series": "EQ",
            "subject": "Bonus 1:1",
            "exDate": "17-Oct-2023",
        },
        {
            "symbol": "RELIANCE",
            "series": "EQ",
            "subject": "Bonus 2:1",
            "exDate": "17-Oct-2023",
        },
        {
            "symbol": "UNKNOWN",
            "series": "EQ",
            "subject": "Dividend - Rs 5 Per Share",
            "exDate": "17-Oct-2023",
        },
    ]
    records = normalize_corporate_actions(raw, {"NSE:RELIANCE"})
    assert len(records) == 1
    assert records[0].ratio == Decimal("3")


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Fundamentals parsing


def test_normalize_statement_periods_joins_metadata_and_converts_lakhs() -> None:
    legacy: list[Mapping[str, Any]] = [
        {
            "symbol": "RELIANCE",
            "seqNumber": "1189823",
            "consolidated": "Non-Consolidated",
            "audited": "Un-Audited",
            "broadCastDate": "16-Jan-2025 20:20:21",
            "period": "Quarterly",
            "fromDate": "01-Oct-2024",
            "toDate": "31-Dec-2024",
        },
        {
            "seqNumber": "999999",
            "consolidated": "-",
            "audited": "Audited",
        },
    ]
    xbrl: list[Mapping[str, Any]] = [
        {
            "symbol": "RELIANCE",
            "seq_Id": "2001",
            "consolidated": "Consolidated",
            "audited": "Audited",
            "creation_Date": "15-Oct-2026 18:00:00",
            "qe_Date": "30-Sep-2026",
        }
    ]
    comparison: list[Mapping[str, Any]] = [
        {
            "re_seq_num": "1189823",
            "re_from_dt": "01-OCT-2024",
            "re_to_dt": "31-DEC-2024",
            "re_total_inc": "13147400",
            "re_net_sale": "12826000",
            "re_net_profit": "872100",
            "re_diluted_eps": None,
            "re_dilut_eps_for_cont_dic_opr": "6.44",
            "re_create_dt": "16-JAN-2025",
        },
        {
            "re_seq_num": "2001",
            "re_from_dt": "01-OCT-2025",
            "re_to_dt": "30-SEP-2026",
            "re_total_inc": None,
            "re_net_sale": "5000000",
            "re_net_profit": "500000",
            "re_diluted_eps": "5.25",
            "re_create_dt": None,
        },
        {
            "re_seq_num": "404",
            "re_from_dt": "01-OCT-2026",
            "re_to_dt": "31-DEC-2026",
            "re_total_inc": "100",
        },
        {
            "re_seq_num": "2001",
            "re_from_dt": "01-APR-2026",
            "re_to_dt": "30-SEP-2026",
            "re_total_inc": "100",
        },
    ]

    records = normalize_statement_periods(
        "NSE:RELIANCE", legacy, xbrl, comparison
    )
    assert len(records) == 2
    quarterly = records[0]
    assert quarterly.period_end == date(2024, 12, 31)
    assert quarterly.period_type == "quarter"
    assert quarterly.basis == "standalone"
    assert quarterly.audited is False
    assert quarterly.as_of == date(2025, 1, 16)
    assert quarterly.revenue == Decimal("1314740000000.0000")
    assert quarterly.net_profit == Decimal("87210000000.0000")
    assert quarterly.diluted_eps == Decimal("6.4400")
    assert quarterly.operating_profit is None
    assert quarterly.total_equity is None
    assert quarterly.total_debt is None

    annual = records[1]
    assert annual.period_end == date(2026, 9, 30)
    assert annual.period_type == "year"
    assert annual.basis == "consolidated"
    assert annual.audited is True
    assert annual.as_of == date(2026, 10, 15)
    assert annual.revenue == Decimal("500000000000.0000")
    assert annual.net_profit == Decimal("50000000000.0000")
    assert annual.diluted_eps == Decimal("5.2500")


def test_normalize_shareholding_and_announcements_filter_and_dedupe() -> None:
    shares = normalize_shareholding(
        "NSE:RELIANCE",
        [
            {
                "date": "30-SEP-2026",
                "pr_and_prgrp": "50.014",
                "public_val": "49.986",
            },
            {"date": "30-SEP-2026", "pr_and_prgrp": "1", "public_val": "2"},
            {"date": "30-JUN-2026", "pr_and_prgrp": "150", "public_val": "-"},
        ],
    )
    assert len(shares) == 2
    june, september = shares
    assert june.quarter == "2026-Q2"
    assert june.promoted_pct is None
    assert june.public_pct is None
    assert june.promoted_holders is None
    assert june.institutional_pct is None
    assert september.quarter == "2026-Q3"
    assert september.as_of == date(2026, 9, 30)
    assert september.promoted_pct == Decimal("50.01")
    assert september.public_pct == Decimal("49.99")

    announcements = normalize_announcements(
        [
            {
                "symbol": "RELIANCE",
                "desc": "Updates",
                "attchmntText": "Board   meeting outcome",
                "attchmntFile": "https://example.invalid/1.pdf",
                "an_dt": "18-Dec-2026 10:00:00",
            },
            {
                "symbol": "RELIANCE",
                "desc": "Updates",
                "attchmntText": "Board meeting outcome",
                "attchmntFile": "https://example.invalid/1.pdf",
                "an_dt": "18-Dec-2026 10:00:00",
            },
            {
                "symbol": "UNKNOWN",
                "desc": "Updates",
                "attchmntText": "Ignored",
                "an_dt": "18-Dec-2026 10:00:00",
            },
            {
                "symbol": "TCS",
                "desc": "Result",
                "sort_date": "2026-12-19 11:30:00",
                "attchmntText": "  Financial results  ",
            },
            {
                "symbol": "RELIANCE",
                "attchmntText": "Missing date",
                "an_dt": "bad-date",
            },
            {
                "symbol": "RELIANCE",
                "an_dt": "18-Dec-2026 10:00:00",
            },
        ],
        {"NSE:RELIANCE", "NSE:TCS"},
    )
    assert len(announcements) == 2
    reliance, tcs = announcements
    assert reliance.instrument_id == "NSE:RELIANCE"
    assert reliance.announcement_date == date(2026, 12, 18)
    assert reliance.title == "Board meeting outcome"
    assert reliance.content_type == "Updates"
    assert reliance.link == "https://example.invalid/1.pdf"
    assert reliance.source == "nse"
    assert tcs.instrument_id == "NSE:TCS"
    assert tcs.announcement_date == date(2026, 12, 19)
    assert tcs.title == "Financial results"
    assert tcs.content_type == "Result"
    assert tcs.link is None


def test_normalize_index_constituents_filters_index_header_and_unknown() -> None:
    raw = [
        {
            "symbol": "RELIANCE",
            "identifier": "NIFTY 50",
        },
        {
            "symbol": "TCS",
            "identifier": "NIFTY 50",
        },
        {
            "symbol": "NIFTY 50",
            "identifier": "NIFTY 50",
        },  # index header row - skipped
        {
            "symbol": "UNKNOWN",
            "identifier": "NIFTY 50",
        },
        {
            "symbol": "INFY",
            "identifier": "NIFTY BANK",
        },
        {
            "symbol": "BAD!",
            "identifier": "NIFTY 50",
        },  # invalid symbol - skipped
    ]
    records = normalize_index_constituents(
        raw,
        known_instruments={"NSE:RELIANCE", "NSE:TCS", "NSE:INFY"},
        snapshot_date=date(2026, 12, 24),
    )
    assert len(records) == 3
    symbols = {r.constituent_symbol for r in records}
    assert symbols == {"RELIANCE", "TCS", "INFY"}
    for record in records:
        assert record.snapshot_date == date(2026, 12, 24)
        assert record.added_at == date(2026, 12, 24)
        assert record.removed_at is None
        assert record.is_constituent is True
    nifty50 = [r for r in records if r.index_name == "NIFTY 50"]
    assert len(nifty50) == 2
    nifty_bank = [r for r in records if r.index_name == "NIFTY BANK"]
    assert len(nifty_bank) == 1
    assert nifty_bank[0].constituent_symbol == "INFY"


# Guards and isolation


def test_off_hours_guard_and_latest_closed_trading_date() -> None:
    cal = FakeCalendar({date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24)})
    with pytest.raises(EodSyncError, match="outside live market hours"):
        eod_sync._assert_off_hours(
            datetime(2026, 12, 24, 10, 0, tzinfo=IST), cal
        )
    eod_sync._assert_off_hours(
        datetime(2026, 12, 24, 8, 0, tzinfo=IST), cal
    )
    eod_sync._assert_off_hours(
        datetime(2026, 12, 24, 16, 0, tzinfo=IST), cal
    )
    assert (
        eod_sync._latest_closed_trading_date(
            datetime(2026, 12, 24, 17, 0, tzinfo=IST), cal
        )
        == date(2026, 12, 24)
    )
    assert (
        eod_sync._latest_closed_trading_date(
            datetime(2026, 12, 24, 10, 0, tzinfo=IST), cal
        )
        == date(2026, 12, 23)
    )
    assert (
        eod_sync._latest_closed_trading_date(
            datetime(2026, 12, 25, 10, 0, tzinfo=IST), cal
        )
        == date(2026, 12, 24)
    )


def test_public_eod_job_rejects_market_hours_without_explicit_date() -> None:
    with pytest.raises(EodSyncError, match="outside live market hours"):
        run_eod_prices(
            now=datetime(2026, 12, 24, 10, 0, tzinfo=IST),
            client=FakeNseClient(),
        )


def test_public_eod_jobs_reject_market_hours_even_with_explicit_dates() -> None:
    now = datetime(2026, 12, 24, 10, 0, tzinfo=IST)
    with pytest.raises(EodSyncError, match="outside live market hours"):
        run_eod_prices(
            trade_date=date(2026, 12, 24),
            now=now,
            client=FakeNseClient(),
        )
    with pytest.raises(EodSyncError, match="outside live market hours"):
        run_corporate_actions(
            from_date=date(2026, 11, 1),
            to_date=date(2027, 1, 31),
            now=now,
            client=FakeNseClient(),
        )
    with pytest.raises(EodSyncError, match="outside live market hours"):
        run_fundamentals(
            from_date=date(2026, 11, 1),
            to_date=date(2027, 1, 31),
            now=now,
            client=FakeNseClient(),
        )


def test_eod_target_requires_live_mode() -> None:
    with pytest.raises(EodSyncError, match="live storage"):
        eod_sync._resolve_database_url(
            Settings(DATA_MODE="mock")
        )
    with pytest.raises(ModeIsolationError, match="LIVE_DATABASE_URL"):
        eod_sync._resolve_database_url(
            Settings(DATA_MODE="live", MARKET_DATA_PROVIDER="upstox")
        )


def test_core_processes_never_import_eod_sync() -> None:
    core_dirs = ("api", "processor", "ingestor", "providers", "db", "core", "contracts")
    offenders: list[str] = []
    for directory in core_dirs:
        for path in (APP_ROOT / directory).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    modules = [node.module]
                else:
                    continue
                offenders.extend(
                    f"{path.relative_to(APP_ROOT)}: {module}"
                    for module in modules
                    if "eod_sync" in module
                )
    assert offenders == []


def test_eod_sync_imports_no_core_processes_or_redis() -> None:
    forbidden_prefixes = (
        "app.api",
        "app.ingestor",
        "app.processor",
        "app.providers",
        "redis",
    )
    offenders: list[str] = []
    model_imports: set[str] = set()
    for path in EOD_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
                if node.module == "app.db.models":
                    model_imports.update(alias.name for alias in node.names)
            else:
                continue
            offenders.extend(
                f"{path.name}: {module}"
                for module in modules
                if any(
                    module == prefix or module.startswith(f"{prefix}.")
                    for prefix in forbidden_prefixes
                )
            )
    assert offenders == []
    assert model_imports == {
        "Announcements",
        "CorporateAction",
        "EodPrice",
        "IndexConstituents",
        "Instrument",
        "NewsFilings",
        "Shareholding",
        "StatementPeriods",
        "SyncLedger",
    }


# ---------------------------------------------------------------------------
# SQLite end-to-end job tests


def test_eod_prices_job_upserts_ledger_and_skips_duplicate_rerun(
    tmp_path: Path,
) -> None:
    bhav = _write(
        tmp_path / "bhav.csv",
        _udiff_csv(
            [
                _udiff_row(
                    "RELIANCE",
                    "EQ",
                    "2500.00",
                    "2520.50",
                    "2490.25",
                    "2510.75",
                    "123456",
                ),
                _udiff_row("TCS", "EQ", "3800", "3810", "3790", "3805", "50000"),
                _udiff_row("BEONE", "BE", "10", "11", "9", "10", "100"),
            ]
        ),
    )
    delivery = _write(
        tmp_path / "delivery.csv",
        _delivery_csv(
            [
                "RELIANCE, EQ, 24-Dec-2026, 2495.00, 80000, 64.80",
                "TCS, EQ, 24-Dec-2026, 3790.00, -, -",
            ]
        ),
    )
    client = FakeNseClient(bhav=bhav, delivery=delivery)
    _, factory = _new_sqlite_factory(tmp_path)
    now = datetime(2026, 12, 24, 16, 30, tzinfo=IST)

    first = run_eod_prices(
        trade_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert first["status"] == "completed"
    assert first["type"] == "eod_prices"
    assert first["rows_affected"] == 2
    assert first["trade_date"] == "2026-12-24"
    state = _db_state(factory)
    assert len(state["prices"]) == 2
    reliance = state["prices"][0]
    assert reliance["instrument_id"] == "NSE:RELIANCE"
    assert reliance["open"] == Decimal("2500.0000")
    assert reliance["close"] == Decimal("2510.7500")
    assert reliance["volume"] == 123456
    assert reliance["delivery_qty"] == 80000
    assert reliance["delivery_percent"] == Decimal("64.8000")
    assert reliance["adjusted"] is False
    assert reliance["source"] == "nse"
    assert state["prices"][1]["delivery_qty"] is None
    assert state["candles"] == 0
    assert state["ledger"][0]["status"] == "completed"
    assert state["ledger"][0]["checksum"] == first["checksum"]
    assert state["ledger"][0]["rows_affected"] == 2

    second = run_eod_prices(
        trade_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert second["status"] == "skipped"
    assert second["rows_affected"] == 0
    state = _db_state(factory)
    assert len(state["prices"]) == 2
    assert [row["status"] for row in state["ledger"]] == ["completed", "skipped"]

    _write(
        bhav,
        _udiff_csv(
            [
                _udiff_row(
                    "RELIANCE",
                    "EQ",
                    "2500.00",
                    "2525.50",
                    "2490.25",
                    "2515.25",
                    "123999",
                ),
                _udiff_row("TCS", "EQ", "3800", "3810", "3790", "3805", "50000"),
            ]
        ),
    )
    changed = run_eod_prices(
        trade_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert changed["status"] == "completed"
    assert changed["rows_affected"] == 2
    state = _db_state(factory)
    assert len(state["prices"]) == 2
    assert state["prices"][0]["close"] == Decimal("2515.2500")
    assert state["prices"][0]["volume"] == 123999

    forced = run_eod_prices(
        trade_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
        force=True,
    )
    assert forced["status"] == "completed"
    state = _db_state(factory)
    assert len(state["prices"]) == 2
    assert [row["status"] for row in state["ledger"]] == [
        "completed",
        "skipped",
        "completed",
        "completed",
    ]
    verified = verify_ledger(session_factory=factory)
    assert verified == {"verified": True, "runs": 4}


def test_eod_prices_job_keeps_prices_when_delivery_unavailable(
    tmp_path: Path,
) -> None:
    bhav = _write(
        tmp_path / "bhav.csv",
        _udiff_csv(
            [_udiff_row("RELIANCE", "EQ", "2500", "2520", "2490", "2510", "1000")]
        ),
    )
    client = FakeNseClient(bhav=bhav, delivery_unavailable=True)
    _, factory = _new_sqlite_factory(tmp_path)

    result = run_eod_prices(
        trade_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=datetime(2026, 12, 24, 17, 0, tzinfo=IST),
    )
    assert result["status"] == "completed"
    assert result["rows_affected"] == 1
    assert "delivery" in result["warnings"][0].lower()
    state = _db_state(factory)
    assert len(state["prices"]) == 1
    assert state["prices"][0]["delivery_qty"] is None
    assert state["prices"][0]["delivery_percent"] is None


def test_corporate_actions_job_filters_upserts_and_is_idempotent(
    tmp_path: Path,
) -> None:
    actions: list[dict[str, Any]] = [
        {
            "symbol": "RELIANCE",
            "series": "EQ",
            "subject": "Bonus 2:1",
            "exDate": "17-Oct-2023",
        },
        {
            "symbol": "TCS",
            "series": "EQ",
            "subject": (
                "Face Value Split (Sub-Division) - From Rs 10/- Per Share "
                "To Re 1/- Per Share"
            ),
            "exDate": "08-Jan-2027",
        },
        {
            "symbol": "INFY",
            "series": "EQ",
            "subject": "Interim Dividend - Rs 8.50 Per Share",
            "exDate": "29-Dec-2026",
        },
        {
            "symbol": "RELIANCE",
            "series": "EQ",
            "subject": "Rights Issue",
            "exDate": "20-Jan-2027",
        },
        {
            "symbol": "UNKNOWN",
            "series": "EQ",
            "subject": "Dividend - Rs 5 Per Share",
            "exDate": "20-Jan-2027",
        },
        {
            "symbol": "83GS2042",
            "series": "GS",
            "subject": "Interest Payment",
            "exDate": "20-Jan-2027",
        },
    ]
    client = FakeNseClient(actions=actions)
    _, factory = _new_sqlite_factory(tmp_path)
    _seed_instruments(factory, ["NSE:RELIANCE", "NSE:TCS", "NSE:INFY"])
    now = datetime(2026, 12, 24, 17, 0, tzinfo=IST)

    first = run_corporate_actions(
        from_date=date(2026, 11, 1),
        to_date=date(2027, 1, 31),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert first["status"] == "completed"
    assert first["rows_affected"] == 3
    assert first["actions"] == 3
    assert first["from_date"] == "2026-11-01"
    assert first["to_date"] == "2027-01-31"
    assert client.action_calls == [
        ("equities", date(2026, 11, 1), date(2027, 1, 31))
    ]
    state = _db_state(factory)
    assert len(state["actions"]) == 3
    by_type = {row["action_type"]: row for row in state["actions"]}
    assert by_type["bonus"]["instrument_id"] == "NSE:RELIANCE"
    assert by_type["bonus"]["ratio"] == Decimal("3.0000")
    assert by_type["split"]["ratio"] == Decimal("10.0000")
    assert by_type["dividend"]["ratio"] == Decimal("8.5000")
    assert state["ledger"][0]["run_type"] == "corporate_actions"
    assert state["ledger"][0]["status"] == "completed"

    second = run_corporate_actions(
        from_date=date(2026, 11, 1),
        to_date=date(2027, 1, 31),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert second["status"] == "skipped"
    state = _db_state(factory)
    assert len(state["actions"]) == 3
    assert [row["status"] for row in state["ledger"]] == ["completed", "skipped"]

    _seed_instruments(factory, ["NSE:UNKNOWN"])
    refreshed = run_corporate_actions(
        from_date=date(2026, 11, 1),
        to_date=date(2027, 1, 31),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert refreshed["status"] == "completed"
    assert refreshed["rows_affected"] == 4
    assert refreshed["actions"] == 4
    state = _db_state(factory)
    assert len(state["actions"]) == 4
    assert [row["status"] for row in state["ledger"]] == [
        "completed",
        "skipped",
        "completed",
    ]

    actions[0]["subject"] = "Bonus 1:1"
    updated = run_corporate_actions(
        from_date=date(2026, 11, 1),
        to_date=date(2027, 1, 31),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert updated["status"] == "completed"
    state = _db_state(factory)
    assert len(state["actions"]) == 4
    bonus = next(row for row in state["actions"] if row["action_type"] == "bonus")
    assert bonus["ratio"] == Decimal("2.0000")


def test_fundamentals_job_upserts_ledger_and_is_idempotent(
    tmp_path: Path,
) -> None:
    client = FakeNseClient(
        legacy_filings={
            "RELIANCE": [
                {
                    "symbol": "RELIANCE",
                    "seqNumber": "1189823",
                    "consolidated": "Non-Consolidated",
                    "audited": "Un-Audited",
                    "broadCastDate": "16-Jan-2025 20:20:21",
                    "period": "Quarterly",
                }
            ],
            "TCS": [
                {
                    "symbol": "TCS",
                    "seqNumber": "3001",
                    "consolidated": "Consolidated",
                    "audited": "Un-Audited",
                    "broadCastDate": "10-Jul-2026 18:00:00",
                    "period": "Quarterly",
                }
            ],
        },
        xbrl_filings={
            "RELIANCE": [
                {
                    "symbol": "RELIANCE",
                    "seq_Id": "2001",
                    "consolidated": "Consolidated",
                    "audited": "Audited",
                    "creation_Date": "15-Oct-2026 18:00:00",
                    "qe_Date": "30-Sep-2026",
                }
            ],
        },
        comparison={
            "RELIANCE": [
                {
                    "re_seq_num": "1189823",
                    "re_from_dt": "01-OCT-2024",
                    "re_to_dt": "31-DEC-2024",
                    "re_total_inc": "13147400",
                    "re_net_profit": "872100",
                    "re_dilut_eps_for_cont_dic_opr": "6.44",
                    "re_create_dt": "16-JAN-2025",
                },
                {
                    "re_seq_num": "2001",
                    "re_from_dt": "01-JUL-2026",
                    "re_to_dt": "30-SEP-2026",
                    "re_total_inc": None,
                    "re_net_sale": "5000000",
                    "re_net_profit": "500000",
                    "re_diluted_eps": "5.25",
                    "re_create_dt": "15-OCT-2026",
                },
            ],
            "TCS": [
                {
                    "re_seq_num": "3001",
                    "re_from_dt": "01-APR-2026",
                    "re_to_dt": "30-JUN-2026",
                    "re_total_inc": "4000000",
                    "re_net_profit": "300000",
                    "re_dilut_eps_for_cont_dic_opr": "10.5",
                    "re_create_dt": "10-JUL-2026",
                }
            ],
        },
        shareholding={
            "RELIANCE": [
                {
                    "symbol": "RELIANCE",
                    "date": "30-SEP-2026",
                    "pr_and_prgrp": "50.01",
                    "public_val": "49.99",
                },
                {
                    "symbol": "RELIANCE",
                    "date": "30-JUN-2026",
                    "pr_and_prgrp": "50.01",
                    "public_val": "49.99",
                },
            ],
            "TCS": [
                {
                    "symbol": "TCS",
                    "date": "31-MAR-2026",
                    "pr_and_prgrp": "71.77",
                    "public_val": "28.23",
                }
            ],
        },
        announcements=[
            {
                "symbol": "RELIANCE",
                "desc": "Updates",
                "attchmntText": "Board meeting outcome",
                "attchmntFile": "https://example.invalid/r.pdf",
                "an_dt": "18-DEC-2026 10:00:00",
            },
            {
                "symbol": "TCS",
                "desc": "Result",
                "attchmntText": "Financial results",
                "attchmntFile": "https://example.invalid/t.pdf",
                "an_dt": "19-DEC-2026 11:30:00",
            },
            {
                "symbol": "UNKNOWN",
                "desc": "Updates",
                "attchmntText": "Ignored",
                "an_dt": "18-DEC-2026 10:00:00",
            },
        ],
        failing_results_symbols={"BADSYM"},
    )
    _, factory = _new_sqlite_factory(tmp_path)
    _seed_instruments(
        factory, ["NSE:RELIANCE", "NSE:TCS", "NSE:BADSYM"]
    )
    now = datetime(2026, 12, 24, 17, 0, tzinfo=IST)

    first = run_fundamentals(
        client=client,
        session_factory=factory,
        now=now,
    )
    assert first["status"] == "completed"
    assert first["type"] == "fundamentals"
    assert first["statement_periods"] == 3
    assert first["shareholding"] == 3
    assert first["announcements"] == 2
    assert first["rows_affected"] == 8
    assert first["from_date"] == "2026-11-24"
    assert first["to_date"] == "2026-12-24"
    assert first["source"] == "nse"
    assert any("BADSYM" in warning for warning in first["warnings"])
    assert client.announcement_calls == [
        ("equities", date(2026, 11, 24), date(2026, 12, 24))
    ]
    assert ("shareholding", "BADSYM") not in client.fundamental_calls

    state = _fundamentals_db_state(factory)
    assert len(state["periods"]) == 3
    reliance_periods = [
        row
        for row in state["periods"]
        if row["instrument_id"] == "NSE:RELIANCE"
    ]
    standalone, consolidated = reliance_periods
    assert standalone["period_type"] == "quarter"
    assert standalone["basis"] == "standalone"
    assert standalone["audited"] is False
    assert standalone["period_end"] == date(2024, 12, 31)
    assert standalone["as_of"] == date(2025, 1, 16)
    assert standalone["revenue"] == Decimal("1314740000000.0000")
    assert standalone["net_profit"] == Decimal("87210000000.0000")
    assert standalone["diluted_eps"] == Decimal("6.4400")
    assert standalone["operating_profit"] is None
    assert consolidated["basis"] == "consolidated"
    assert consolidated["audited"] is True
    assert consolidated["revenue"] == Decimal("500000000000.0000")
    assert consolidated["net_profit"] == Decimal("50000000000.0000")
    assert consolidated["diluted_eps"] == Decimal("5.2500")
    tcs_period = next(
        row for row in state["periods"] if row["instrument_id"] == "NSE:TCS"
    )
    assert tcs_period["period_end"] == date(2026, 6, 30)
    assert tcs_period["period_type"] == "quarter"
    assert tcs_period["basis"] == "consolidated"
    assert tcs_period["audited"] is False
    assert tcs_period["as_of"] == date(2026, 7, 10)
    assert tcs_period["revenue"] == Decimal("400000000000.0000")

    assert len(state["shareholding"]) == 3
    reliance_shares = [
        row
        for row in state["shareholding"]
        if row["instrument_id"] == "NSE:RELIANCE"
    ]
    assert [row["quarter"] for row in reliance_shares] == [
        "2026-Q2",
        "2026-Q3",
    ]
    assert reliance_shares[1]["promoted_pct"] == Decimal("50.01")
    assert reliance_shares[1]["public_pct"] == Decimal("49.99")
    assert reliance_shares[1]["institutional_pct"] is None
    assert reliance_shares[1]["promoted_holders"] is None
    tcs_share = next(
        row for row in state["shareholding"] if row["instrument_id"] == "NSE:TCS"
    )
    assert tcs_share["quarter"] == "2026-Q1"
    assert tcs_share["promoted_pct"] == Decimal("71.77")
    assert tcs_share["public_pct"] == Decimal("28.23")

    assert len(state["announcements"]) == 2
    reliance_announcement, tcs_announcement = state["announcements"]
    assert reliance_announcement["instrument_id"] == "NSE:RELIANCE"
    assert reliance_announcement["announcement_date"] == date(2026, 12, 18)
    assert reliance_announcement["title"] == "Board meeting outcome"
    assert reliance_announcement["content_type"] == "Updates"
    assert reliance_announcement["link"] == "https://example.invalid/r.pdf"
    assert reliance_announcement["source"] == "nse"
    assert tcs_announcement["title"] == "Financial results"
    assert state["ledger"][0]["run_type"] == "fundamentals"
    assert state["ledger"][0]["status"] == "completed"
    assert state["ledger"][0]["checksum"] == first["checksum"]
    assert state["ledger"][0]["rows_affected"] == 8

    second = run_fundamentals(
        client=client,
        session_factory=factory,
        now=now,
    )
    assert second["status"] == "skipped"
    assert second["rows_affected"] == 0
    assert second["statement_periods"] == 0
    assert second["shareholding"] == 0
    assert second["announcements"] == 0
    state = _fundamentals_db_state(factory)
    assert len(state["periods"]) == 3
    assert len(state["shareholding"]) == 3
    assert len(state["announcements"]) == 2
    assert [row["status"] for row in state["ledger"]] == [
        "completed",
        "skipped",
    ]

    client.announcements_payload.append(
        {
            "symbol": "TCS",
            "desc": "Updates",
            "attchmntText": "New announcement",
            "attchmntFile": "https://example.invalid/t2.pdf",
            "an_dt": "20-DEC-2026 09:00:00",
        }
    )
    client.shareholding_payload["TCS"][0]["public_val"] = "28.24"
    refreshed = run_fundamentals(
        client=client,
        session_factory=factory,
        now=now,
    )
    assert refreshed["status"] == "completed"
    assert refreshed["statement_periods"] == 3
    assert refreshed["shareholding"] == 3
    assert refreshed["announcements"] == 1
    assert refreshed["rows_affected"] == 7
    state = _fundamentals_db_state(factory)
    assert len(state["announcements"]) == 3
    tcs_share = next(
        row for row in state["shareholding"] if row["instrument_id"] == "NSE:TCS"
    )
    assert tcs_share["public_pct"] == Decimal("28.24")
    assert [row["status"] for row in state["ledger"]] == [
        "completed",
        "skipped",
        "completed",
    ]

    forced = run_fundamentals(
        client=client,
        session_factory=factory,
        now=now,
        force=True,
    )
    assert forced["status"] == "completed"
    assert forced["statement_periods"] == 3
    assert forced["shareholding"] == 3
    assert forced["announcements"] == 0
    assert forced["rows_affected"] == 6
    state = _fundamentals_db_state(factory)
    assert len(state["announcements"]) == 3
    assert [row["status"] for row in state["ledger"]] == [
        "completed",
        "skipped",
        "completed",
        "completed",
    ]
    assert verify_ledger(session_factory=factory) == {
        "verified": True,
        "runs": 4,
    }


def test_index_constituents_job_replaces_snapshot_and_is_idempotent(
    tmp_path: Path,
) -> None:
    client = FakeNseClient(
        index_constituents_payload={
            "NIFTY 50": [
                {"symbol": "RELIANCE", "identifier": "NIFTY 50"},
                {"symbol": "TCS", "identifier": "NIFTY 50"},
                {"symbol": "INFY", "identifier": "NIFTY 50"},
                {"symbol": "NIFTY 50", "identifier": "NIFTY 50"},
                {"symbol": "BAD!", "identifier": "NIFTY 50"},
            ],
            "NIFTY BANK": [
                {"symbol": "HDFCBANK", "identifier": "NIFTY BANK"},
                {"symbol": "ICICIBANK", "identifier": "NIFTY BANK"},
            ],
        }
    )
    _, factory = _new_sqlite_factory(tmp_path)
    _seed_instruments(
        factory,
        [
            "NSE:RELIANCE",
            "NSE:TCS",
            "NSE:INFY",
            "NSE:HDFCBANK",
            "NSE:ICICIBANK",
        ],
    )
    now = datetime(2026, 12, 24, 17, 0, tzinfo=IST)

    first = run_index_constituents(
        indices=["NIFTY 50", "NIFTY BANK"],
        snapshot_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert first["status"] == "completed"
    assert first["type"] == "index_constituents"
    assert first["indices"] == 2
    assert first["snapshot_date"] == "2026-12-24"
    assert first["rows_per_index"] == {"NIFTY 50": 3, "NIFTY BANK": 2}
    assert first["rows_affected"] == 5
    assert first["source"] == "nse"
    assert client.index_calls == ["NIFTY 50", "NIFTY BANK"]

    state = _index_constituents_db_state(factory)
    assert len(state["constituents"]) == 5
    nifty50 = [
        row for row in state["constituents"] if row["index_name"] == "NIFTY 50"
    ]
    assert [row["constituent_symbol"] for row in nifty50] == ["INFY", "RELIANCE", "TCS"]
    assert all(row["is_constituent"] for row in nifty50)
    assert all(row["snapshot_date"] == date(2026, 12, 24) for row in nifty50)
    assert all(row["added_at"] == date(2026, 12, 24) for row in nifty50)
    assert all(row["removed_at"] is None for row in nifty50)
    assert state["ledger"][0]["run_type"] == "index_constituents"
    assert state["ledger"][0]["status"] == "completed"
    assert state["ledger"][0]["checksum"] == first["checksum"]
    assert state["ledger"][0]["rows_affected"] == 5

    # Idempotent rerun: same data -> skipped
    second = run_index_constituents(
        indices=["NIFTY 50", "NIFTY BANK"],
        snapshot_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert second["status"] == "skipped"
    assert second["rows_affected"] == 0
    state = _index_constituents_db_state(factory)
    assert len(state["constituents"]) == 5
    assert [row["status"] for row in state["ledger"]] == [
        "completed",
        "skipped",
    ]

    # New snapshot date for NIFTY 50 with a removed constituent
    client.index_constituents_payload["NIFTY 50"] = [
        {"symbol": "RELIANCE", "identifier": "NIFTY 50"},
        {"symbol": "TCS", "identifier": "NIFTY 50"},
    ]
    refreshed = run_index_constituents(
        indices=["NIFTY 50", "NIFTY BANK"],
        snapshot_date=date(2026, 12, 25),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert refreshed["status"] == "completed"
    assert refreshed["rows_per_index"] == {"NIFTY 50": 2, "NIFTY BANK": 2}
    assert refreshed["rows_affected"] == 4
    state = _index_constituents_db_state(factory)
    # NIFTY 50 at 2026-12-24 still has 3 rows; NIFTY 50 at 2026-12-25 has 2
    nifty50_24 = [
        row
        for row in state["constituents"]
        if row["index_name"] == "NIFTY 50"
        and row["snapshot_date"] == date(2026, 12, 24)
    ]
    nifty50_25 = [
        row
        for row in state["constituents"]
        if row["index_name"] == "NIFTY 50"
        and row["snapshot_date"] == date(2026, 12, 25)
    ]
    assert len(nifty50_24) == 3
    assert len(nifty50_25) == 2
    assert [row["constituent_symbol"] for row in nifty50_25] == ["RELIANCE", "TCS"]
    assert [row["status"] for row in state["ledger"]] == [
        "completed",
        "skipped",
        "completed",
    ]

    # Force rerun on same date+indices replaces snapshot again
    forced = run_index_constituents(
        indices=["NIFTY 50"],
        snapshot_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
        force=True,
    )
    assert forced["status"] == "completed"
    assert forced["rows_per_index"] == {"NIFTY 50": 2}
    assert forced["rows_affected"] == 2
    state = _index_constituents_db_state(factory)
    nifty50_24 = [
        row
        for row in state["constituents"]
        if row["index_name"] == "NIFTY 50"
        and row["snapshot_date"] == date(2026, 12, 24)
    ]
    assert len(nifty50_24) == 2  # INFY removed by force rerun
    assert [row["status"] for row in state["ledger"]] == [
        "completed",
        "skipped",
        "completed",
        "completed",
    ]
    assert verify_ledger(session_factory=factory) == {
        "verified": True,
        "runs": 4,
    }


# ---------------------------------------------------------------------------
# News / filings unit tests


def test_normalize_news_filings_press_releases_and_circulars() -> None:
    rows = [
        {
            "headline": "NSE circular on trading holidays",
            "publish_date": "2026-12-22",
            "link": "https://nseindia.com/circulars/123",
            "content_type": "circular",
            "category": "CMLS",
            "source": "nse",
        },
        {
            "title": "Press release: new listing",
            "date": "2026-12-23",
            "url": "https://nseindia.com/press/456",
            "type": "press_release",
            "dept_code": "IPO",
            "source": "nse",
        },
        {
            "headline": "NSE circular on trading holidays",
            "dt": "2026-12-22",
            "file": "https://nseindia.com/circulars/123",
            "source": "nse",
        },
        {
            "headline": "",
            "publish_date": "2026-12-24",
            "source": "nse",
        },
    ]
    records = normalize_news_filings(rows)
    assert len(records) == 2  # duplicate + empty headline skipped
    assert records[0].headline == "NSE circular on trading holidays"
    assert records[0].published_date == date(2026, 12, 22)
    assert records[0].category == "CMLS"
    assert records[1].headline == "Press release: new listing"
    assert records[1].published_date == date(2026, 12, 23)
    assert records[1].category == "IPO"


def test_normalize_news_filings_skips_invalid_rows() -> None:
    records = normalize_news_filings(
        [
            {},  # no headline, no date
            {"headline": "No date"},  # no date
            {"publish_date": "not-a-date", "headline": "Bad date"},  # bad date
        ]
    )
    assert records == []


def test_news_filings_checksum_deterministic() -> None:
    records = [
        NewsFilingsRecord(
            headline="Test headline",
            content_type="circular",
            link="https://example.com/1",
            source="nse",
            published_date=date(2026, 12, 22),
            category="CMLS",
        )
    ]
    h1 = _news_filings_checksum(records)
    h2 = _news_filings_checksum(records)
    assert h1 == h2
    assert len(h1) == 64


def test_run_news_filings_off_hours_with_mock_client(tmp_path: Path) -> None:
    class FakeClient:
        def press_releases(self, from_date, to_date):
            return {
                "data": [
                    {
                        "headline": "Test press release",
                        "date": "2026-12-23",
                        "link": "https://example.com/pr1",
                        "type": "press_release",
                        "source": "nse",
                    }
                ]
            }

        def circulars(self, subject, dept_code, from_date, to_date):
            return {
                "data": [
                    {
                        "headline": "Test circular",
                        "publish_date": "2026-12-22",
                        "link": "https://example.com/circ1",
                        "content_type": "circular",
                        "category": "CMLS",
                        "source": "nse",
                    }
                ]
            }

    client = FakeClient()
    _, factory = _new_sqlite_factory(tmp_path)
    now = datetime(2026, 12, 24, 17, 0, tzinfo=IST)

    first = run_news_filings(
        from_date=date(2026, 12, 20),
        to_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert first["status"] == "completed"
    assert first["rows_affected"] == 2
    assert first["from_date"] == "2026-12-20"
    assert first["to_date"] == "2026-12-24"

    # Same checksum -> skipped on rerun
    second = run_news_filings(
        from_date=date(2026, 12, 20),
        to_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
    )
    assert second["status"] == "skipped"
    assert second["rows_affected"] == 0

    # Force rerun replaces
    forced = run_news_filings(
        from_date=date(2026, 12, 20),
        to_date=date(2026, 12, 24),
        client=client,
        session_factory=factory,
        now=now,
        force=True,
    )
    assert forced["status"] == "completed"
    assert forced["rows_affected"] == 2


def test_run_news_filings_rejects_market_hours(tmp_path: Path) -> None:
    _, factory = _new_sqlite_factory(tmp_path)
    now = datetime(2026, 12, 24, 10, 30, tzinfo=IST)  # 10:30 IST
    with pytest.raises(EodSyncError):
        run_news_filings(
            client=None,
            session_factory=factory,
            now=now,
        )
