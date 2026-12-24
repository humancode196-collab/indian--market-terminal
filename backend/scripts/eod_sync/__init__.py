"""Off-hours NSE EOD sync jobs.

Runs only outside live market hours (or with an explicit backfill date) and
writes only to live storage tables: ``eod_prices``, ``corporate_actions`` and
``sync_ledger``. Never touches ``md:ticks``, ``snap:*`` or ``candles_1m``.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import importlib
import io
import json
import re
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol, TypeAlias, TypeVar
from zoneinfo import ZoneInfo

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.dialects.postgresql import insert as pg_insert  # noqa: E402
from sqlalchemy.dialects.sqlite import insert as sqlite_insert  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.calendar import calendar as market_calendar  # noqa: E402
from app.core.settings import Settings, get_settings  # noqa: E402
from app.db.models import (  # noqa: E402
    CorporateAction,
    EodPrice,
    Instrument,
    SyncLedger,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = PROJECT_ROOT / "data"

SOURCE_NAME = "nse"
IST = ZoneInfo("Asia/Kolkata")
MARKET_HOURS_START = time(9, 0)
MARKET_CLOSE = time(16, 0)

SessionFactory: TypeAlias = async_sessionmaker[AsyncSession]
T = TypeVar("T")
CsvSource: TypeAlias = bytes | str | Path

_SYMBOL_RE = re.compile(r"^[A-Z0-9&-]+$")
_CHECKSUM_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_DELIVERY_PERCENT = Decimal("100")
_BONUS_RATIO_RE = re.compile(r"(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)")
_SPLIT_FACE_RE = re.compile(
    r"\bfrom\s+(?:rs\.?\s*|re\.?\s*)?(\d+(?:\.\d+)?)"
    r"[^0-9]*?\bto\s+(?:rs\.?\s*|re\.?\s*)?(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_DIVIDEND_AMOUNT_RE = re.compile(
    r"\b(?:rs\.?|re\.?)\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


class EodSyncError(RuntimeError):
    """Raised for unsafe, unavailable, or malformed EOD sync inputs."""


class TradingCalendar(Protocol):
    def is_trading_day(self, day: date) -> bool: ...


@dataclass(frozen=True)
class DeliveryData:
    qty: int | None
    percent: Decimal | None


@dataclass(frozen=True)
class EodPriceRecord:
    instrument_id: str
    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    delivery_qty: int | None
    delivery_percent: Decimal | None
    source: str
    adjusted: bool


@dataclass(frozen=True)
class CorporateActionRecord:
    instrument_id: str
    ex_date: date
    action_type: str
    ratio: Decimal | None


# ---------------------------------------------------------------------------
# Guards and configuration


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(IST)
    if now.tzinfo is None:
        return now.replace(tzinfo=IST)
    return now.astimezone(IST)


def _coerce_date(value: date | datetime, field_name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise EodSyncError(f"{field_name} must be a date")


def _assert_off_hours(
    now: datetime, calendar: TradingCalendar | None = None
) -> None:
    """Reject execution during the live cash session (09:00-16:00 IST)."""
    local = _normalize_now(now)
    cal = calendar or market_calendar
    if cal.is_trading_day(local.date()) and (
        MARKET_HOURS_START <= local.time() < MARKET_CLOSE
    ):
        raise EodSyncError(
            "EOD sync runs only outside live market hours (before 09:00 IST or "
            "from 16:00 IST on trading days)"
        )


def _latest_closed_trading_date(
    now: datetime, calendar: TradingCalendar | None = None
) -> date:
    local = _normalize_now(now)
    cal = calendar or market_calendar
    candidate = local.date()
    if not (cal.is_trading_day(candidate) and local.time() >= MARKET_CLOSE):
        candidate -= timedelta(days=1)
    for _ in range(20):
        if cal.is_trading_day(candidate):
            return candidate
        candidate -= timedelta(days=1)
    raise EodSyncError("could not find a closed NSE trading day within 20 days")


def _resolve_database_url(settings: Settings | None = None) -> str:
    cfg = settings or get_settings()
    if not cfg.is_live:
        raise EodSyncError(
            "eod_sync writes only to live storage; set DATA_MODE=live with "
            "LIVE_DATABASE_URL and LIVE_REDIS_URL"
        )
    cfg.validate_mode_isolation()
    url = cfg.resolved_database_url
    if not url:
        raise EodSyncError("LIVE_DATABASE_URL is required for eod_sync")
    return url


async def _with_db(
    operation: Callable[[SessionFactory], Awaitable[T]],
    session_factory: SessionFactory | None = None,
) -> T:
    engine: AsyncEngine | None = None
    factory = session_factory
    if factory is None:
        engine = create_async_engine(_resolve_database_url(), poolclass=NullPool)
        factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        return await operation(factory)
    finally:
        if engine is not None:
            await engine.dispose()


# ---------------------------------------------------------------------------
# Checksums


def _dataset_checksum(*chunks: bytes) -> str:
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(len(chunk).to_bytes(8, "big"))
        digest.update(chunk)
    return digest.hexdigest()


def compute_config_checksum() -> str:
    """Compute a SHA-256 fingerprint of EOD config inputs (CLI diagnostics)."""
    digest = hashlib.sha256()
    for key_file in (
        PROJECT_ROOT / "backend" / "requirements-eod.txt",
        DATA_DIR / "nse_holidays_2027.json",
    ):
        if key_file.exists():
            digest.update(key_file.name.encode("utf-8"))
            digest.update(key_file.read_bytes())
    return digest.hexdigest()


_compute_checksum = compute_config_checksum


# ---------------------------------------------------------------------------
# CSV parsing


def _source_bytes(source: CsvSource) -> bytes:
    if isinstance(source, bytes):
        return source
    if isinstance(source, str):
        if "\n" in source or "\r" in source:
            return source.encode("utf-8")
        source = Path(source)
    try:
        return source.read_bytes()
    except OSError as exc:
        raise EodSyncError(f"NSE CSV unreadable: {source}") from exc


def _decode_csv(source: CsvSource) -> tuple[set[str], list[dict[str, str]]]:
    try:
        text = _source_bytes(source).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise EodSyncError("NSE CSV is not valid UTF-8") from exc
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise EodSyncError("NSE CSV has no header row")
    headers = [(name or "").strip() for name in reader.fieldnames]
    reader.fieldnames = headers
    rows: list[dict[str, str]] = []
    for raw in reader:
        row = {
            (key or "").strip(): (value or "").strip()
            for key, value in raw.items()
            if key is not None
        }
        if any(row.values()):
            rows.append(row)
    return set(headers), rows


def _parse_decimal(value: str | None) -> Decimal | None:
    if value is None:
        return None
    cleaned = value.strip().replace(",", "")
    if cleaned.upper() in {"", "-", "--", "NA", "N/A", "NULL"}:
        return None
    try:
        parsed = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not parsed.is_finite():
        return None
    return parsed


def _parse_int(value: str | None) -> int | None:
    parsed = _parse_decimal(value)
    if parsed is None or parsed != parsed.to_integral_value():
        return None
    return int(parsed)


def parse_delivery_csv(source: CsvSource) -> dict[str, DeliveryData]:
    """Parse NSE sec_bhavdata_full CSV into ``{SYMBOL: DeliveryData}``."""
    headers, rows = _decode_csv(source)
    required = {"SYMBOL", "SERIES", "DELIV_QTY", "DELIV_PER"}
    if not required <= headers:
        raise EodSyncError(
            "unrecognised NSE delivery bhavcopy columns: "
            f"missing {sorted(required - headers)}"
        )
    delivery: dict[str, DeliveryData] = {}
    for row in rows:
        if row.get("SERIES", "").upper() != "EQ":
            continue
        symbol = row.get("SYMBOL", "").strip().upper()
        if not symbol or not _SYMBOL_RE.fullmatch(symbol):
            continue
        qty = _parse_int(row.get("DELIV_QTY"))
        if qty is not None and qty < 0:
            qty = None
        pct = _parse_decimal(row.get("DELIV_PER"))
        if pct is not None and (pct < 0 or pct > _MAX_DELIVERY_PERCENT):
            pct = None
        delivery[symbol] = DeliveryData(qty=qty, percent=pct)
    return delivery


def parse_bhavcopy_csv(
    source: CsvSource,
    trade_date: date | datetime,
    delivery: Mapping[str, DeliveryData] | None = None,
) -> list[EodPriceRecord]:
    """Parse UDIFF or legacy NSE equity bhavcopy CSV into EOD price rows."""
    report_date = _coerce_date(trade_date, "trade_date")
    headers, rows = _decode_csv(source)
    udiff = {
        "TckrSymb",
        "SctySrs",
        "OpnPric",
        "HghPric",
        "LwPric",
        "ClsPric",
        "TtlTradgVol",
    } <= headers
    legacy = {
        "SYMBOL",
        "SERIES",
        "OPEN",
        "HIGH",
        "LOW",
        "CLOSE",
        "TOTTRDQTY",
    } <= headers
    if not udiff and not legacy:
        raise EodSyncError("unrecognised NSE bhavcopy CSV format")

    by_symbol: dict[str, EodPriceRecord] = {}
    for row in rows:
        if udiff:
            symbol = row.get("TckrSymb", "").strip().upper()
            series = row.get("SctySrs", "").strip().upper()
            open_raw = row.get("OpnPric")
            high_raw = row.get("HghPric")
            low_raw = row.get("LwPric")
            close_raw = row.get("ClsPric")
            volume_raw = row.get("TtlTradgVol")
        else:
            symbol = row.get("SYMBOL", "").strip().upper()
            series = row.get("SERIES", "").strip().upper()
            open_raw = row.get("OPEN")
            high_raw = row.get("HIGH")
            low_raw = row.get("LOW")
            close_raw = row.get("CLOSE")
            volume_raw = row.get("TOTTRDQTY")
        if series != "EQ" or not symbol or not _SYMBOL_RE.fullmatch(symbol):
            continue
        open_ = _parse_decimal(open_raw)
        high = _parse_decimal(high_raw)
        low = _parse_decimal(low_raw)
        close = _parse_decimal(close_raw)
        volume = _parse_int(volume_raw)
        if (
            open_ is None
            or high is None
            or low is None
            or close is None
            or volume is None
            or min(open_, high, low, close) <= 0
            or volume < 0
        ):
            continue
        info = (delivery or {}).get(symbol)
        by_symbol[symbol] = EodPriceRecord(
            instrument_id=f"NSE:{symbol}",
            date=report_date,
            open=open_,
            high=high,
            low=low,
            close=close,
            volume=volume,
            delivery_qty=info.qty if info else None,
            delivery_percent=info.percent if info else None,
            source=SOURCE_NAME,
            adjusted=False,
        )
    return [by_symbol[symbol] for symbol in sorted(by_symbol)]


# ---------------------------------------------------------------------------
# Corporate action parsing


def _parse_nse_date(value: Any) -> date | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text == "-":
        return None
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_corporate_action(
    raw: Mapping[str, Any],
) -> CorporateActionRecord | None:
    """Normalise one NSE corporate-action row.

    ``ratio`` semantics: price-adjustment factor for splits/bonuses
    (old face / new face for splits; ``(new + old) / old`` for bonuses), and
    dividend amount per share for dividends. Unsupported action types return
    ``None`` and are skipped.
    """
    symbol = str(raw.get("symbol") or "").strip().upper()
    if not symbol or not _SYMBOL_RE.fullmatch(symbol):
        return None
    series = str(raw.get("series") or "").strip().upper()
    if series and series not in {"EQ", "BE"}:
        return None
    ex_date = _parse_nse_date(raw.get("exDate") or raw.get("ex_date"))
    if ex_date is None:
        return None
    subject = str(raw.get("subject") or "").strip()
    lowered = subject.lower()
    action_type: str
    ratio: Decimal | None = None

    if "bonus" in lowered:
        action_type = "bonus"
        match = _BONUS_RATIO_RE.search(subject)
        if match:
            new_shares = Decimal(match.group(1))
            held_shares = Decimal(match.group(2))
            if held_shares > 0:
                ratio = (new_shares + held_shares) / held_shares
    elif "split" in lowered or "sub-division" in lowered or "subdivision" in lowered:
        action_type = "split"
        match = _SPLIT_FACE_RE.search(subject)
        if match:
            old_face = Decimal(match.group(1))
            new_face = Decimal(match.group(2))
            if old_face > 0 and new_face > 0:
                ratio = old_face / new_face
    elif "dividend" in lowered:
        action_type = "dividend"
        match = _DIVIDEND_AMOUNT_RE.search(subject)
        if match:
            ratio = Decimal(match.group(1))
    else:
        return None

    return CorporateActionRecord(
        instrument_id=f"NSE:{symbol}",
        ex_date=ex_date,
        action_type=action_type,
        ratio=ratio,
    )


def normalize_corporate_actions(
    raw_actions: Iterable[Mapping[str, Any]],
    known_instruments: set[str] | None = None,
) -> list[CorporateActionRecord]:
    """Parse, filter to known instruments, and dedupe corporate actions."""
    deduped: dict[tuple[str, date, str], CorporateActionRecord] = {}
    for raw in raw_actions:
        if not isinstance(raw, Mapping):
            continue
        record = parse_corporate_action(raw)
        if record is None:
            continue
        if (
            known_instruments is not None
            and record.instrument_id not in known_instruments
        ):
            continue
        deduped[(record.instrument_id, record.ex_date, record.action_type)] = record
    return [deduped[key] for key in sorted(deduped)]


def _corporate_actions_checksum(records: list[CorporateActionRecord]) -> str:
    payload = json.dumps(
        [
            {
                "instrument_id": record.instrument_id,
                "ex_date": record.ex_date.isoformat(),
                "action_type": record.action_type,
                "ratio": None if record.ratio is None else str(record.ratio),
            }
            for record in records
        ],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _dataset_checksum(b"corporate_actions", payload)


# ---------------------------------------------------------------------------
# NSE client and fetching


def _open_nse_client(folder: Path) -> Any:
    try:
        nse_module = importlib.import_module("nse")
    except ImportError as exc:
        raise EodSyncError(
            "nse package is not installed; install backend/requirements-eod.txt "
            "in the isolated EOD environment"
        ) from exc
    return nse_module.NSE(folder)


def _is_unavailable_error(exc: Exception) -> bool:
    return any(cls.__name__ == "NSEFileUnavailableError" for cls in type(exc).__mro__)


def _fetch_eod_prices(
    client: Any, trade_date: date, folder: Path
) -> tuple[list[EodPriceRecord], str, list[str]]:
    try:
        bhav_path = Path(client.equity_bhavcopy(trade_date, folder=folder))
    except Exception as exc:
        if _is_unavailable_error(exc):
            raise EodSyncError(
                f"NSE equity bhavcopy unavailable for {trade_date}: {exc}"
            ) from exc
        raise EodSyncError(f"failed to fetch NSE equity bhavcopy: {exc}") from exc
    try:
        bhav_bytes = bhav_path.read_bytes()
    except OSError as exc:
        raise EodSyncError(f"downloaded bhavcopy unreadable: {bhav_path}") from exc

    warnings: list[str] = []
    delivery_bytes = b""
    delivery_map: dict[str, DeliveryData] = {}
    try:
        delivery_path = Path(client.delivery_bhavcopy(trade_date, folder=folder))
    except Exception as exc:
        if _is_unavailable_error(exc):
            warnings.append(
                "NSE delivery bhavcopy unavailable; prices stored without "
                "delivery fields"
            )
        else:
            raise EodSyncError(
                f"failed to fetch NSE delivery bhavcopy: {exc}"
            ) from exc
    else:
        try:
            delivery_bytes = delivery_path.read_bytes()
        except OSError as exc:
            raise EodSyncError(
                f"downloaded delivery bhavcopy unreadable: {delivery_path}"
            ) from exc
        delivery_map = parse_delivery_csv(delivery_bytes)

    records = parse_bhavcopy_csv(bhav_bytes, trade_date, delivery_map)
    if not records:
        raise EodSyncError(f"no EQ rows found in NSE bhavcopy for {trade_date}")
    checksum = _dataset_checksum(
        b"eod_prices",
        trade_date.isoformat().encode("ascii"),
        bhav_bytes,
        b"delivery",
        delivery_bytes,
    )
    return records, checksum, warnings


def _fetch_corporate_actions(
    client: Any, from_date: date, to_date: date
) -> list[Mapping[str, Any]]:
    try:
        raw = client.actions(
            segment="equities", from_date=from_date, to_date=to_date
        )
    except Exception as exc:
        raise EodSyncError(
            f"failed to fetch NSE corporate actions: {exc}"
        ) from exc
    if not isinstance(raw, list):
        raise EodSyncError("NSE corporate actions response was not a list")
    return raw


# ---------------------------------------------------------------------------
# Database writes and ledger


def _dialect_session_insert(
    session: AsyncSession, table: Any
) -> Any:
    bind = session.get_bind()
    dialect = bind.dialect.name
    if dialect == "postgresql":
        return pg_insert(table)
    if dialect == "sqlite":
        return sqlite_insert(table)
    raise EodSyncError(f"unsupported database dialect for EOD sync: {dialect}")


async def _upsert_eod_prices(
    session: AsyncSession, records: list[EodPriceRecord]
) -> int:
    if not records:
        return 0
    insert = _dialect_session_insert(session, EodPrice)
    stmt = insert.values([asdict(record) for record in records])
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "date"],
        set_={
            "open": stmt.excluded.open,
            "high": stmt.excluded.high,
            "low": stmt.excluded.low,
            "close": stmt.excluded.close,
            "volume": stmt.excluded.volume,
            "delivery_qty": func.coalesce(
                stmt.excluded.delivery_qty, EodPrice.delivery_qty
            ),
            "delivery_percent": func.coalesce(
                stmt.excluded.delivery_percent, EodPrice.delivery_percent
            ),
            "source": stmt.excluded.source,
            "adjusted": stmt.excluded.adjusted,
        },
    )
    await session.execute(stmt)
    return len(records)


async def _upsert_corporate_actions(
    session: AsyncSession, records: list[CorporateActionRecord]
) -> int:
    if not records:
        return 0
    insert = _dialect_session_insert(session, CorporateAction)
    stmt = insert.values([asdict(record) for record in records])
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "ex_date", "action_type"],
        set_={"ratio": stmt.excluded.ratio},
    )
    await session.execute(stmt)
    return len(records)


async def _latest_ledger_row(
    session: AsyncSession, run_type: str
) -> SyncLedger | None:
    result = await session.execute(
        select(SyncLedger)
        .where(SyncLedger.run_type == run_type)
        .order_by(SyncLedger.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _add_ledger_entry(  # noqa: PLR0913
    session: AsyncSession,
    *,
    run_type: str,
    run_at: datetime,
    status: str,
    checksum: str,
    rows_affected: int,
) -> int:
    session.add(
        SyncLedger(
            run_type=run_type,
            run_at=run_at,
            status=status,
            checksum=checksum,
            rows_affected=rows_affected,
        )
    )
    await session.flush()
    count_result = await session.execute(
        select(func.count()).select_from(SyncLedger)
    )
    return int(count_result.scalar_one())


def _base_result(  # noqa: PLR0913
    *,
    status: str,
    run_type: str,
    checksum: str,
    rows_affected: int,
    ledger_entries: int,
    run_at: datetime,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": status,
        "type": run_type,
        "checksum": checksum,
        "rows_affected": rows_affected,
        "ledger_entries": ledger_entries,
        "run_at": run_at.astimezone(timezone.utc).isoformat(),
    }
    if extra:
        result.update(extra)
    return result


async def _commit_eod_prices(
    factory: SessionFactory,
    *,
    records: list[EodPriceRecord],
    checksum: str,
    force: bool,
    run_at: datetime,
) -> dict[str, Any]:
    async with factory() as session:
        latest = await _latest_ledger_row(session, "eod_prices")
        if (
            not force
            and latest is not None
            and latest.status in {"completed", "skipped"}
            and latest.checksum == checksum
        ):
            entries = await _add_ledger_entry(
                session,
                run_type="eod_prices",
                run_at=run_at,
                status="skipped",
                checksum=checksum,
                rows_affected=0,
            )
            await session.commit()
            return _base_result(
                status="skipped",
                run_type="eod_prices",
                checksum=checksum,
                rows_affected=0,
                ledger_entries=entries,
                run_at=run_at,
            )
        rows = await _upsert_eod_prices(session, records)
        entries = await _add_ledger_entry(
            session,
            run_type="eod_prices",
            run_at=run_at,
            status="completed",
            checksum=checksum,
            rows_affected=rows,
        )
        await session.commit()
        return _base_result(
            status="completed",
            run_type="eod_prices",
            checksum=checksum,
            rows_affected=rows,
            ledger_entries=entries,
            run_at=run_at,
        )


async def _commit_corporate_actions(
    factory: SessionFactory,
    *,
    raw_actions: Iterable[Mapping[str, Any]],
    force: bool,
    run_at: datetime,
) -> tuple[dict[str, Any], list[CorporateActionRecord]]:
    async with factory() as session:
        known_result = await session.execute(select(Instrument.instrument_id))
        known = set(known_result.scalars().all())
        records = normalize_corporate_actions(raw_actions, known)
        checksum = _corporate_actions_checksum(records)
        latest = await _latest_ledger_row(session, "corporate_actions")
        if (
            not force
            and latest is not None
            and latest.status in {"completed", "skipped"}
            and latest.checksum == checksum
        ):
            entries = await _add_ledger_entry(
                session,
                run_type="corporate_actions",
                run_at=run_at,
                status="skipped",
                checksum=checksum,
                rows_affected=0,
            )
            await session.commit()
            return (
                _base_result(
                    status="skipped",
                    run_type="corporate_actions",
                    checksum=checksum,
                    rows_affected=0,
                    ledger_entries=entries,
                    run_at=run_at,
                ),
                records,
            )
        rows = await _upsert_corporate_actions(session, records)
        entries = await _add_ledger_entry(
            session,
            run_type="corporate_actions",
            run_at=run_at,
            status="completed",
            checksum=checksum,
            rows_affected=rows,
        )
        await session.commit()
        return (
            _base_result(
                status="completed",
                run_type="corporate_actions",
                checksum=checksum,
                rows_affected=rows,
                ledger_entries=entries,
                run_at=run_at,
            ),
            records,
        )


# ---------------------------------------------------------------------------
# Public jobs


def run_eod_prices(
    *,
    force: bool = False,
    trade_date: date | datetime | None = None,
    client: Any | None = None,
    session_factory: SessionFactory | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Sync official (unadjusted) NSE daily bars into ``eod_prices``."""
    local_now = _normalize_now(now)
    _assert_off_hours(local_now)
    if trade_date is not None:
        report_date = _coerce_date(trade_date, "trade_date")
    else:
        report_date = _latest_closed_trading_date(local_now)
    if session_factory is None:
        _resolve_database_url()

    with tempfile.TemporaryDirectory(prefix="eod_sync_") as tmp:
        folder = Path(tmp)
        if client is None:
            with _open_nse_client(folder) as active_client:
                records, checksum, warnings = _fetch_eod_prices(
                    active_client, report_date, folder
                )
        else:
            records, checksum, warnings = _fetch_eod_prices(
                client, report_date, folder
            )

    run_at = local_now.astimezone(timezone.utc)

    async def operation(factory: SessionFactory) -> dict[str, Any]:
        return await _commit_eod_prices(
            factory,
            records=records,
            checksum=checksum,
            force=force,
            run_at=run_at,
        )

    result = asyncio.run(_with_db(operation, session_factory))
    result["trade_date"] = report_date.isoformat()
    result["source"] = SOURCE_NAME
    if warnings:
        result["warnings"] = warnings
    return result


def run_corporate_actions(  # noqa: PLR0913
    *,
    force: bool = False,
    from_date: date | datetime | None = None,
    to_date: date | datetime | None = None,
    client: Any | None = None,
    session_factory: SessionFactory | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Sync NSE split/bonus/dividend actions into ``corporate_actions``."""
    local_now = _normalize_now(now)
    _assert_off_hours(local_now)
    explicit_range = from_date is not None or to_date is not None
    if explicit_range:
        end_date = _coerce_date(to_date, "to_date") if to_date else local_now.date()
        start_date = (
            _coerce_date(from_date, "from_date")
            if from_date
            else end_date - timedelta(days=30)
        )
        if start_date > end_date:
            raise EodSyncError("from_date must be on or before to_date")
    else:
        today = local_now.date()
        start_date = today - timedelta(days=30)
        end_date = today + timedelta(days=90)
    if session_factory is None:
        _resolve_database_url()

    if client is None:
        with tempfile.TemporaryDirectory(prefix="eod_sync_") as tmp:
            with _open_nse_client(Path(tmp)) as active_client:
                raw_actions = _fetch_corporate_actions(
                    active_client, start_date, end_date
                )
    else:
        raw_actions = _fetch_corporate_actions(client, start_date, end_date)

    run_at = local_now.astimezone(timezone.utc)

    async def operation(
        factory: SessionFactory,
    ) -> tuple[dict[str, Any], list[CorporateActionRecord]]:
        return await _commit_corporate_actions(
            factory,
            raw_actions=raw_actions,
            force=force,
            run_at=run_at,
        )

    result, records = asyncio.run(_with_db(operation, session_factory))
    result["from_date"] = start_date.isoformat()
    result["to_date"] = end_date.isoformat()
    result["source"] = SOURCE_NAME
    result["actions"] = len(records)
    return result


def run_fundamentals(*, force: bool = False) -> dict[str, Any]:
    """Placeholder retained for the next slice: NSE fundamentals sync."""
    raise EodSyncError(
        "fundamentals sync is not implemented yet; eod_prices and "
        "corporate_actions are implemented"
    )


def verify_ledger(
    *, session_factory: SessionFactory | None = None
) -> dict[str, Any]:
    """Validate recorded EOD sync ledger rows."""
    if session_factory is None:
        _resolve_database_url()

    async def operation(factory: SessionFactory) -> dict[str, Any]:
        async with factory() as session:
            result = await session.execute(
                select(SyncLedger).order_by(SyncLedger.id)
            )
            rows = list(result.scalars().all())
            for row in rows:
                if (
                    not row.run_type
                    or row.run_at is None
                    or row.status not in {"completed", "skipped"}
                    or not row.checksum
                    or not _CHECKSUM_RE.fullmatch(row.checksum)
                ):
                    return {
                        "verified": False,
                        "runs": len(rows),
                        "error": f"invalid ledger row id={row.id}",
                    }
            return {"verified": True, "runs": len(rows)}

    return asyncio.run(_with_db(operation, session_factory))


__all__ = [
    "SOURCE_NAME",
    "CorporateActionRecord",
    "DeliveryData",
    "EodPriceRecord",
    "EodSyncError",
    "compute_config_checksum",
    "normalize_corporate_actions",
    "parse_bhavcopy_csv",
    "parse_corporate_action",
    "parse_delivery_csv",
    "run_corporate_actions",
    "run_eod_prices",
    "run_fundamentals",
    "verify_ledger",
]
