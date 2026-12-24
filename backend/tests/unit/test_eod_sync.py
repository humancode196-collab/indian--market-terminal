"""Off-hours EOD sync tests: parsing, guards, ledger, and idempotent upserts."""

from __future__ import annotations

import ast
import asyncio
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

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
    Base,
    Candle1m,
    CorporateAction,
    EodPrice,
    Instrument,
    SyncLedger,
)
from scripts import eod_sync
from scripts.eod_sync import (
    EodSyncError,
    normalize_corporate_actions,
    parse_bhavcopy_csv,
    parse_corporate_action,
    parse_delivery_csv,
    run_corporate_actions,
    run_eod_prices,
    run_fundamentals,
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
    ) -> None:
        self.bhav = bhav
        self.delivery = delivery
        self.delivery_unavailable = delivery_unavailable
        self.actions_payload = actions or []
        self.price_calls: list[date] = []
        self.action_calls: list[tuple[str, date | None, date | None]] = []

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
        "CorporateAction",
        "EodPrice",
        "Instrument",
        "SyncLedger",
    }


def test_run_fundamentals_fails_clearly_until_implemented() -> None:
    with pytest.raises(EodSyncError, match="not implemented"):
        run_fundamentals()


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
