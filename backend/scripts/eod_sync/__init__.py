"""Off-hours NSE EOD sync jobs.

Runs only outside live market hours (or with an explicit backfill date) and
writes only to live storage tables: ``eod_prices``, ``corporate_actions``,
``statement_periods``, ``shareholding``, ``announcements``,
``index_constituents``, ``instruments`` and ``sync_ledger``.
Never touches ``md:ticks``, ``snap:*`` or ``candles_1m``.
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
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol, TypeAlias, TypeVar
from zoneinfo import ZoneInfo

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from sqlalchemy import delete, func, select  # noqa: E402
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
    Announcements,
    CorporateAction,
    EodPrice,
    IndexConstituents,
    Instrument,
    NewsFilings,
    Shareholding,
    StatementPeriods,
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
_MONEY_FROM_LAKH = Decimal("100000")
_MONEY_QUANT = Decimal("0.0001")
_PERCENT_QUANT = Decimal("0.01")
_MAX_PERCENT = Decimal("100")
# Financial-year spans in days used to classify statement periods.
_QUARTER_MIN_DAYS = 75
_QUARTER_MAX_DAYS = 110
_YEAR_MIN_DAYS = 350
_YEAR_MAX_DAYS = 380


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


@dataclass(frozen=True)
class StatementPeriodRecord:
    instrument_id: str
    period_end: date
    period_type: str
    basis: str
    audited: bool | None
    revenue: Decimal | None
    operating_profit: Decimal | None
    net_profit: Decimal | None
    diluted_eps: Decimal | None
    total_equity: Decimal | None
    total_debt: Decimal | None
    as_of: date


@dataclass(frozen=True)
class ShareholdingRecord:
    instrument_id: str
    quarter: str
    promoted_holders: int | None
    institutional_holders: int | None
    public_holders: int | None
    promoted_pct: Decimal | None
    institutional_pct: Decimal | None
    public_pct: Decimal | None
    as_of: date


@dataclass(frozen=True)
class AnnouncementRecord:
    instrument_id: str
    announcement_date: date
    title: str
    content_type: str | None
    link: str | None
    source: str


@dataclass(frozen=True)
class IndexConstituentRecord:
    instrument_id: str
    index_name: str
    constituent_symbol: str
    is_constituent: bool
    added_at: date | None
    removed_at: date | None
    snapshot_date: date


@dataclass(frozen=True)
class InstrumentRecord:
    instrument_id: str
    exchange: str
    symbol: str
    name: str | None
    isin: str | None
    sector: str | None
    segment: str | None


@dataclass(frozen=True)
class NewsFilingsRecord:
    headline: str
    content_type: str | None
    link: str | None
    source: str
    published_date: date
    category: str | None


@dataclass(frozen=True)
class FundamentalsPayload:
    statement_periods: list[StatementPeriodRecord]
    shareholding: list[ShareholdingRecord]
    announcements: list[AnnouncementRecord]
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _FilingMetadata:
    basis: str
    audited: bool | None
    as_of: date | None
    period_type: str | None
    period_start: date | None
    period_end: date | None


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
    for fmt in (
        "%d-%b-%Y",
        "%d-%m-%Y",
        "%Y-%m-%d",
        "%d/%m/%Y",
        "%d-%b-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_numeric(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    return _parse_decimal(str(value))


def _first_value(raw: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = raw.get(key)
        if value not in (None, ""):
            return value
    return None


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _money_from_lakh(value: Any) -> Decimal | None:
    parsed = _parse_numeric(value)
    if parsed is None:
        return None
    return (parsed * _MONEY_FROM_LAKH).quantize(_MONEY_QUANT)


def _decimal4(value: Any) -> Decimal | None:
    parsed = _parse_numeric(value)
    if parsed is None:
        return None
    return parsed.quantize(_MONEY_QUANT)


def _percent(value: Any) -> Decimal | None:
    parsed = _parse_numeric(value)
    if parsed is None or parsed < 0 or parsed > _MAX_PERCENT:
        return None
    return parsed.quantize(_PERCENT_QUANT)


def _parse_basis(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text or text == "-":
        return None
    if "non-consolidated" in text or "non consolidated" in text or "standalone" in text:
        return "standalone"
    if "consolidated" in text:
        return "consolidated"
    return None


def _parse_audited(value: Any) -> bool | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text or text == "-":
        return None
    if "un-audited" in text or "unaudited" in text or "not audited" in text:
        return False
    if "audited" in text:
        return True
    return None


def _classify_period(start: date | None, end: date) -> str | None:
    if start is None or end < start:
        return None
    span = (end - start).days + 1
    if _QUARTER_MIN_DAYS <= span <= _QUARTER_MAX_DAYS:
        return "quarter"
    if _YEAR_MIN_DAYS <= span <= _YEAR_MAX_DAYS:
        return "year"
    return None


def _period_type_from_metadata(raw: Mapping[str, Any]) -> str | None:
    text = " ".join(
        str(raw.get(key) or "") for key in ("period", "relatingTo", "type_Sub")
    ).lower()
    if "quarter" in text:
        return "quarter"
    if "annual" in text or "year" in text:
        return "year"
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
# Fundamentals parsing


def _parse_filing_metadata(raw: Mapping[str, Any]) -> _FilingMetadata | None:
    seq = _clean_text(
        _first_value(raw, ("seqNumber", "seq_Id", "seq_id", "seqId"))
    )
    basis = _parse_basis(
        _first_value(raw, ("consolidated", "basis", "consolidation"))
    )
    if not seq or basis is None:
        return None
    as_of = _parse_nse_date(
        _first_value(
            raw,
            (
                "creation_Date",
                "broadcast_Date",
                "broadCastDate",
                "filingDate",
                "broadcastDate",
                "exchdisstime",
            ),
        )
    )
    period_start = _parse_nse_date(
        _first_value(raw, ("fromDate", "from_date"))
    )
    period_end = _parse_nse_date(
        _first_value(raw, ("toDate", "qe_Date", "period_end"))
    )
    return _FilingMetadata(
        basis=basis,
        audited=_parse_audited(raw.get("audited")),
        as_of=as_of,
        period_type=_period_type_from_metadata(raw),
        period_start=period_start,
        period_end=period_end,
    )


def normalize_statement_periods(    instrument_id: str,
    legacy_filings: Iterable[Mapping[str, Any]] = (),
    xbrl_filings: Iterable[Mapping[str, Any]] = (),
    comparison_rows: Iterable[Mapping[str, Any]] = (),
) -> list[StatementPeriodRecord]:
    """Join NSE filing metadata with results-comparison numeric rows.

    ``results_comparison`` monetary figures are inRupees lakhs and converted
    to full rupees here. Basis and audit status come from filing metadata keyed
    by filing sequence number; rows without metadata are skipped so
    consolidated and standalone figures are never mixed. Fields not present in
    the NSE comparison payload remain ``None``.
    """
    metadata: dict[str, _FilingMetadata] = {}
    for collection in (legacy_filings, xbrl_filings):
        for raw in collection:
            if not isinstance(raw, Mapping):
                continue
            parsed = _parse_filing_metadata(raw)
            if parsed is None:
                continue
            seq = _clean_text(
                _first_value(raw, ("seqNumber", "seq_Id", "seq_id", "seqId"))
            )
            if seq is not None:
                metadata[seq] = parsed

    records: dict[tuple[date, str, str], StatementPeriodRecord] = {}
    for raw in comparison_rows:
        if not isinstance(raw, Mapping):
            continue
        seq = _clean_text(
            _first_value(raw, ("re_seq_num", "seqNumber", "seq_Id"))
        )
        if seq is None:
            continue
        meta = metadata.get(seq)
        if meta is None:
            continue
        period_end = (
            _parse_nse_date(_first_value(raw, ("re_to_dt", "toDate")))
            or meta.period_end
        )
        if period_end is None:
            continue
        period_start = (
            _parse_nse_date(_first_value(raw, ("re_from_dt", "fromDate")))
            or meta.period_start
        )
        period_type = (
            _classify_period(period_start, period_end) or meta.period_type
        )
        if period_type is None:
            continue
        as_of = (
            _parse_nse_date(_first_value(raw, ("re_create_dt",)))
            or meta.as_of
            or period_end
        )
        record = StatementPeriodRecord(
            instrument_id=instrument_id,
            period_end=period_end,
            period_type=period_type,
            basis=meta.basis,
            audited=meta.audited,
            revenue=_money_from_lakh(
                _first_value(raw, ("re_total_inc", "re_net_sale"))
            ),
            operating_profit=None,
            net_profit=_money_from_lakh(
                _first_value(raw, ("re_net_profit",))
            ),
            diluted_eps=_decimal4(
                _first_value(
                    raw,
                    ("re_diluted_eps", "re_dilut_eps_for_cont_dic_opr"),
                )
            ),
            total_equity=None,
            total_debt=None,
            as_of=as_of,
        )
        key = (record.period_end, record.period_type, record.basis)
        existing = records.get(key)
        if existing is None or record.as_of >= existing.as_of:
            records[key] = record
    return [records[key] for key in sorted(records)]


def normalize_shareholding(
    instrument_id: str,
    raw_rows: Iterable[Mapping[str, Any]],
) -> list[ShareholdingRecord]:
    """Parse NSE shareholding-pattern rows into ``ShareholdingRecord`` values.

    NSE supplies promoter-group and public percentages plus an as-on date.
    Institutional percentages and holder counts are not in that payload and
    stay ``None``. The API returns latest records first, so the first valid
    row per as-on date wins.
    """
    records: dict[tuple[str, date], ShareholdingRecord] = {}
    for raw in raw_rows:
        if not isinstance(raw, Mapping):
            continue
        as_of = _parse_nse_date(
            _first_value(raw, ("date", "as_of", "asOnDate"))
        )
        if as_of is None:
            continue
        quarter = f"{as_of.year}-Q{(as_of.month - 1) // 3 + 1}"
        key = (quarter, as_of)
        if key in records:
            continue
        records[key] = ShareholdingRecord(
            instrument_id=instrument_id,
            quarter=quarter,
            promoted_holders=None,
            institutional_holders=None,
            public_holders=None,
            promoted_pct=_percent(
                _first_value(raw, ("pr_and_prgrp", "promoted_pct"))
            ),
            institutional_pct=None,
            public_pct=_percent(
                _first_value(raw, ("public_val", "public_pct"))
            ),
            as_of=as_of,
        )
    return sorted(
        records.values(),
        key=lambda record: (record.instrument_id, record.as_of, record.quarter),
    )


def normalize_announcements(
    raw_rows: Iterable[Mapping[str, Any]],
    known_instruments: set[str] | None = None,
) -> list[AnnouncementRecord]:
    """Parse NSE corporate announcements and filter to known instruments."""
    records: dict[tuple[str, date, str, str | None], AnnouncementRecord] = {}
    for raw in raw_rows:
        if not isinstance(raw, Mapping):
            continue
        symbol = str(raw.get("symbol") or "").strip().upper()
        if not symbol or not _SYMBOL_RE.fullmatch(symbol):
            continue
        instrument_id = f"NSE:{symbol}"
        if (
            known_instruments is not None
            and instrument_id not in known_instruments
        ):
            continue
        announcement_date = _parse_nse_date(
            _first_value(
                raw,
                ("an_dt", "sort_date", "announcement_date", "exchdisstime"),
            )
        )
        if announcement_date is None:
            continue
        content_type = _clean_text(raw.get("desc") or raw.get("content_type"))
        title = _clean_text(
            _first_value(raw, ("attchmntText", "title", "desc"))
        )
        if not title:
            continue
        link = _clean_text(_first_value(raw, ("attchmntFile", "link")))
        record = AnnouncementRecord(
            instrument_id=instrument_id,
            announcement_date=announcement_date,
            title=title,
            content_type=content_type,
            link=link,
            source=SOURCE_NAME,
        )
        records[(instrument_id, announcement_date, title, link)] = record
    return sorted(
        records.values(),
        key=lambda record: (
            record.instrument_id,
            record.announcement_date,
            record.title,
            record.link or "",
        ),
    )


def _json_record(record: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for key, value in asdict(record).items():
        if isinstance(value, date):
            payload[key] = value.isoformat()
        elif isinstance(value, Decimal):
            payload[key] = str(value)
        else:
            payload[key] = value
    return payload


def _fundamentals_checksum(
    periods: list[StatementPeriodRecord],
    shareholdings: list[ShareholdingRecord],
    announcements: list[AnnouncementRecord],
) -> str:
    payload = json.dumps(
        {
            "statement_periods": [_json_record(record) for record in periods],
            "shareholding": [
                _json_record(record) for record in shareholdings
            ],
            "announcements": [
                _json_record(record) for record in announcements
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _dataset_checksum(b"fundamentals", payload)


# ---------------------------------------------------------------------------
# Index constituents parsing and fetching


@dataclass(frozen=True)
class _IndexConstituentEntry:
    symbol: str
    is_constituent: bool = True


def normalize_index_constituents(
    raw_rows: Iterable[Mapping[str, Any]],
    known_instruments: set[str] | None = None,
    snapshot_date: date | None = None,
) -> list[IndexConstituentRecord]:
    """Parse NSE index-constituent rows into ``IndexConstituentRecord`` values.

    Entries whose symbol matches the index name itself (the index header row)
    are skipped. Unknown symbols (not in ``known_instruments``) are skipped
    when ``known_instruments`` is supplied, mirroring corporate-action filtering.
    """
    if snapshot_date is None:
        snapshot_date = date.today()
    records: dict[tuple[str, str, str, date], IndexConstituentRecord] = {}
    for raw in raw_rows:
        if not isinstance(raw, Mapping):
            continue
        symbol = str(raw.get("symbol") or "").strip().upper()
        if not symbol or not _SYMBOL_RE.fullmatch(symbol):
            continue
        instrument_id = f"NSE:{symbol}"
        if (
            known_instruments is not None
            and instrument_id not in known_instruments
        ):
            continue
        index_name = str(
            raw.get("identifier") or raw.get("index") or ""
        ).strip().upper()
        if not index_name:
            continue
        key = (instrument_id, index_name, symbol, snapshot_date)
        if key in records:
            continue
        records[key] = IndexConstituentRecord(
            instrument_id=instrument_id,
            index_name=index_name,
            constituent_symbol=symbol,
            is_constituent=True,
            added_at=snapshot_date,
            removed_at=None,
            snapshot_date=snapshot_date,
        )
    return sorted(
        records.values(),
        key=lambda record: (record.index_name, record.constituent_symbol),
    )


def normalize_instruments(
    raw_rows: Iterable[Mapping[str, Any]],
) -> list[InstrumentRecord]:
    """Parse NSE instrument-master rows into ``InstrumentRecord`` values.

    Entries without a valid symbol or instrument ID are skipped. Duplicate
    symbols are deduped (first valid occurrence wins).
    """
    records: dict[str, InstrumentRecord] = {}
    for raw in raw_rows:
        if not isinstance(raw, Mapping):
            continue
        symbol = str(raw.get("symbol") or "").strip().upper()
        if not symbol or not _SYMBOL_RE.fullmatch(symbol):
            continue
        instrument_id = f"NSE:{symbol}"
        if instrument_id in records:
            continue
        records[instrument_id] = InstrumentRecord(
            instrument_id=instrument_id,
            exchange="NSE",
            symbol=symbol,
            name=_clean_text(
                raw.get("companyName") or raw.get("name") or raw.get("desc")
            ),
            isin=_clean_text(raw.get("isin") or raw.get("isin_no")),
            sector=_clean_text(raw.get("sector") or raw.get("smIndustry")),
            segment=str(raw.get("segment") or raw.get("marketType") or "EQ"),
        )
    return sorted(
        records.values(),
        key=lambda record: (record.instrument_id,),
    )


def _fetch_index_constituents(
    client: Any, index_name: str
) -> list[Mapping[str, Any]]:
    try:
        raw = client.list_equity_stocks_by_index(index=index_name)
    except Exception as exc:
        raise EodSyncError(
            f"failed to fetch NSE index constituents for {index_name}: {exc}"
        ) from exc
    if not isinstance(raw, Mapping):
        raise EodSyncError(
            f"NSE index constituents response for {index_name} was not an object"
        )
    return _mapping_items(raw.get("data"), f"index constituents for {index_name}")


def _fetch_all_index_constituents(
    client: Any, index_names: list[str]
) -> dict[str, list[Mapping[str, Any]]]:
    result: dict[str, list[Mapping[str, Any]]] = {}
    for index_name in index_names:
        result[index_name] = _fetch_index_constituents(client, index_name)
    return result


def _fetch_instrument_master(
    client: Any,
) -> list[Mapping[str, Any]]:
    """Fetch NSE instrument master from multiple endpoints.

    Collects symbols from equity indices, F&O underlying, ETFs, SME, and SGB
    endpoints, then enriches each symbol with meta info (ISIN, sector, segment)
    via ``equity_meta_info``.
    """
    symbols: set[str] = set()

    for index_name in ("NIFTY 50", "NIFTY BANK", "NIFTY MIDCAP 100"):
        _collect_index_symbols(client, index_name, symbols)
    _collect_fno_underlying(client, symbols)
    _collect_list_endpoint(client, "list_etf", "etf", symbols)
    _collect_list_endpoint(client, "list_sme", "sme", symbols)
    _collect_list_endpoint(client, "list_sgb", "sgb", symbols)

    enriched: list[Mapping[str, Any]] = []
    for symbol in sorted(symbols):
        try:
            meta = client.equity_meta_info(symbol)
            if isinstance(meta, Mapping):
                enriched.append(meta)
        except Exception:
            enriched.append({"symbol": symbol})

    return enriched


def _collect_index_symbols(
    client: Any, index_name: str, symbols: set[str]
) -> None:
    try:
        raw = client.list_equity_stocks_by_index(index=index_name)
        rows = _mapping_items(raw.get("data"), f"index constituents for {index_name}")
        for row in rows:
            symbol = str(row.get("symbol") or "").strip().upper()
            if symbol and _SYMBOL_RE.fullmatch(symbol):
                symbols.add(symbol)
    except EodSyncError:
        pass


def _collect_fno_underlying(client: Any, symbols: set[str]) -> None:
    try:
        raw = client.fetch_fno_underlying()
        rows = _mapping_items(raw, "fno underlying")
        for row in rows:
            symbol = str(row.get("symbol") or "").strip().upper()
            if symbol and _SYMBOL_RE.fullmatch(symbol):
                symbols.add(symbol)
        if isinstance(raw, Mapping):
            data = raw.get("data", [])
            if isinstance(data, list):
                for row in data:
                    if isinstance(row, Mapping):
                        symbol = str(row.get("symbol") or "").strip().upper()
                        if symbol and _SYMBOL_RE.fullmatch(symbol):
                            symbols.add(symbol)
    except EodSyncError:
        pass


def _collect_list_endpoint(
    client: Any, method_name: str, label: str, symbols: set[str]
) -> None:
    try:
        method = getattr(client, method_name)
        raw = method()
        rows = (
            _mapping_items(raw.get("data"), label)
            if isinstance(raw, Mapping)
            else []
        )
        for row in rows:
            symbol = str(row.get("symbol") or "").strip().upper()
            if symbol and _SYMBOL_RE.fullmatch(symbol):
                symbols.add(symbol)
    except EodSyncError:
        pass


def _index_constituents_checksum(records: list[IndexConstituentRecord]) -> str:
    payload = json.dumps(
        [
            {
                "instrument_id": record.instrument_id,
                "index_name": record.index_name,
                "constituent_symbol": record.constituent_symbol,
                "snapshot_date": record.snapshot_date.isoformat(),
            }
            for record in records
        ],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _dataset_checksum(b"index_constituents", payload)


def _instruments_checksum(records: list[InstrumentRecord]) -> str:
    payload = json.dumps(
        [
            {
                "instrument_id": record.instrument_id,
                "exchange": record.exchange,
                "symbol": record.symbol,
                "name": record.name,
                "isin": record.isin,
                "sector": record.sector,
                "segment": record.segment,
            }
            for record in records
        ],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _dataset_checksum(b"instruments", payload)


def normalize_news_filings(
    raw_rows: Iterable[Mapping[str, Any]],
) -> list[NewsFilingsRecord]:
    """Parse NSE press releases and circulars into ``NewsFilingsRecord`` values.

    Entries without a valid headline or published_date are skipped.
    Duplicate (headline, published_date, source) tuples are deduped
    (first valid occurrence wins).
    """
    records: dict[tuple[str, date | None, str], NewsFilingsRecord] = {}
    for raw in raw_rows:
        if not isinstance(raw, Mapping):
            continue
        headline = _clean_text(
            _first_value(raw, ("headline", "title", "subject", "description"))
        )
        if not headline:
            continue
        published_date = _parse_nse_date(
            _first_value(
                raw,
                ("publish_date", "published_date", "date", "release_date", "dt"),
            )
        )
        if published_date is None:
            continue
        key = (
            headline,
            published_date,
            str(raw.get("source") or "nse"),
        )
        if key in records:
            continue
        records[key] = NewsFilingsRecord(
            headline=headline,
            content_type=_clean_text(raw.get("content_type") or raw.get("type")),
            link=_clean_text(
                _first_value(raw, ("link", "url", "file", "attachment"))
            ),
            source=str(raw.get("source") or "nse"),
            published_date=published_date,
            category=_clean_text(
                raw.get("category") or raw.get("dept_code") or raw.get("dept")
            ),
        )
    return sorted(
        records.values(),
        key=lambda record: (record.published_date, record.headline),
    )


def _news_filings_checksum(records: list[NewsFilingsRecord]) -> str:
    payload = json.dumps(
        [
            {
                "headline": record.headline,
                "content_type": record.content_type,
                "link": record.link,
                "source": record.source,
                "published_date": (
                    record.published_date.isoformat()
                    if record.published_date
                    else None
                ),
                "category": record.category,
            }
            for record in records
        ],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _dataset_checksum(b"news_filings", payload)


async def _replace_news_filings(
    session: AsyncSession,
    records: list[NewsFilingsRecord],
) -> int:
    """Replace news filings data in ``news_filings`` table.

    Deletes all existing rows for each (headline, published_date, source)
    combination, then inserts the new snapshot.
    """
    if not records:
        return 0
    keys = {
        (r.headline, r.published_date, r.source) for r in records
    }
    for key in keys:
        await session.execute(
            delete(NewsFilings).where(
                NewsFilings.headline == key[0],
                NewsFilings.published_date == key[1],
                NewsFilings.source == key[2],
            )
        )
    session.add_all([NewsFilings(**asdict(record)) for record in records])
    await session.flush()
    return len(records)


async def _commit_news_filings_run(
    session: AsyncSession,
    *,
    force: bool,
    run_at: datetime,
    checksum: str,
    total_rows: int,
) -> tuple[dict[str, Any], list[str]]:
    latest = await _latest_ledger_row(session, "news_filings")
    if (
        not force
        and latest is not None
        and latest.status in {"completed", "skipped"}
        and latest.checksum == checksum
    ):
        entries = await _add_ledger_entry(
            session,
            run_type="news_filings",
            run_at=run_at,
            status="skipped",
            checksum=checksum,
            rows_affected=0,
        )
        await session.commit()
        result = _base_result(
            status="skipped",
            run_type="news_filings",
            checksum=checksum,
            rows_affected=0,
            ledger_entries=entries,
            run_at=run_at,
        )
        return result, []
    entries = await _add_ledger_entry(
        session,
        run_type="news_filings",
        run_at=run_at,
        status="completed",
        checksum=checksum,
        rows_affected=total_rows,
    )
    await session.commit()
    result = _base_result(
        status="completed",
        run_type="news_filings",
        checksum=checksum,
        rows_affected=total_rows,
        ledger_entries=entries,
        run_at=run_at,
    )
    return result, []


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


def _fetch_press_releases(
    client: Any, from_date: date, to_date: date
) -> list[Mapping[str, Any]]:
    """Fetch NSE press releases for a date range."""
    try:
        raw = client.press_releases(from_date=from_date, to_date=to_date)
    except Exception as exc:
        raise EodSyncError(
            f"failed to fetch NSE press releases: {exc}"
        ) from exc
    return _mapping_items(
        raw.get("data") if isinstance(raw, Mapping) else raw,
        "press releases",
    )


def _fetch_circulars(
    client: Any, from_date: date, to_date: date, dept_code: str | None = None
) -> list[Mapping[str, Any]]:
    """Fetch NSE circulars for a date range."""
    try:
        raw = client.circulars(
            subject=None,
            dept_code=dept_code,
            from_date=from_date,
            to_date=to_date,
        )
    except Exception as exc:
        raise EodSyncError(
            f"failed to fetch NSE circulars: {exc}"
        ) from exc
    return _mapping_items(
        raw.get("data") if isinstance(raw, Mapping) else raw,
        "circulars",
    )


def _fetch_news_filings(
    client: Any, from_date: date, to_date: date, dept_code: str | None = None
) -> list[Mapping[str, Any]]:
    """Fetch NSE press releases and circulars for a date range.

    Combines both sources into a single list of raw rows tagged with
    their origin so the normalizer can assign the correct ``source``.
    """
    records: list[Mapping[str, Any]] = []
    try:
        releases = _fetch_press_releases(client, from_date, to_date)
    except EodSyncError:
        releases = []
    records.extend(
        {**row, "source": "nse_press_release"} for row in releases
    )
    try:
        circulars = _fetch_circulars(client, from_date, to_date, dept_code)
    except EodSyncError:
        circulars = []
    records.extend(
        {**row, "source": "nse_circular"} for row in circulars
    )
    return records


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


def _mapping_items(raw: Any, label: str) -> list[Mapping[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise EodSyncError(f"NSE {label} response was not a list")
    return [item for item in raw if isinstance(item, Mapping)]


def _extract_xbrl_filings(raw: Any) -> list[Mapping[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, Mapping):
        raise EodSyncError(
            "NSE integrated financial results response was not an object"
        )
    return _mapping_items(
        raw.get("data"), "integrated financial results"
    )


def _extract_comparison_rows(raw: Any) -> list[Mapping[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, Mapping):
        raise EodSyncError(
            "NSE results comparison response was not an object"
        )
    return _mapping_items(raw.get("resCmpData"), "results comparison")


def _fetch_symbol_fundamentals(
    client: Any, symbol: str, instrument_id: str
) -> tuple[list[StatementPeriodRecord], list[ShareholdingRecord]]:
    try:
        legacy = client.financial_results(
            segment="equities", period="quarterly", symbol=symbol
        )
    except Exception as exc:
        raise EodSyncError(
            f"failed to fetch NSE financial results for {symbol}: {exc}"
        ) from exc
    try:
        xbrl = client.financial_results_with_xbrl(
            symbol=symbol, index="equities"
        )
    except Exception as exc:
        raise EodSyncError(
            f"failed to fetch NSE XBRL results for {symbol}: {exc}"
        ) from exc
    try:
        comparison = client.results_comparison(symbol)
    except Exception as exc:
        raise EodSyncError(
            f"failed to fetch NSE results comparison for {symbol}: {exc}"
        ) from exc
    try:
        shareholding_raw = client.shareholding(symbol)
    except Exception as exc:
        raise EodSyncError(
            f"failed to fetch NSE shareholding for {symbol}: {exc}"
        ) from exc

    periods = normalize_statement_periods(
        instrument_id,
        legacy_filings=_mapping_items(legacy, "financial results"),
        xbrl_filings=_extract_xbrl_filings(xbrl),
        comparison_rows=_extract_comparison_rows(comparison),
    )
    shareholdings = normalize_shareholding(
        instrument_id,
        _mapping_items(shareholding_raw, "shareholding"),
    )
    return periods, shareholdings


def _fetch_announcements(
    client: Any, from_date: date, to_date: date
) -> list[Mapping[str, Any]]:
    try:
        raw = client.announcements(
            index="equities", from_date=from_date, to_date=to_date
        )
    except Exception as exc:
        raise EodSyncError(
            f"failed to fetch NSE announcements: {exc}"
        ) from exc
    return _mapping_items(raw, "announcements")


def _fetch_fundamentals(
    client: Any,
    known: Mapping[str, str],
    from_date: date,
    to_date: date,
) -> FundamentalsPayload:
    periods: list[StatementPeriodRecord] = []
    shareholdings: list[ShareholdingRecord] = []
    warnings: list[str] = []
    for instrument_id, symbol in sorted(
        known.items(), key=lambda item: (item[1], item[0])
    ):
        try:
            symbol_periods, symbol_shareholding = _fetch_symbol_fundamentals(
                client, symbol, instrument_id
            )
        except EodSyncError as exc:
            warnings.append(str(exc))
            continue
        periods.extend(symbol_periods)
        shareholdings.extend(symbol_shareholding)

    raw_announcements = (
        _fetch_announcements(client, from_date, to_date) if known else []
    )
    announcements = normalize_announcements(
        raw_announcements, set(known)
    )
    return FundamentalsPayload(
        statement_periods=sorted(
            periods,
            key=lambda record: (
                record.instrument_id,
                record.period_end,
                record.period_type,
                record.basis,
            ),
        ),
        shareholding=sorted(
            shareholdings,
            key=lambda record: (
                record.instrument_id,
                record.as_of,
                record.quarter,
            ),
        ),
        announcements=announcements,
        warnings=warnings,
    )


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


async def _upsert_statement_periods(
    session: AsyncSession, records: list[StatementPeriodRecord]
) -> int:
    if not records:
        return 0
    insert = _dialect_session_insert(session, StatementPeriods)
    stmt = insert.values([asdict(record) for record in records])
    stmt = stmt.on_conflict_do_update(
        index_elements=[
            "instrument_id",
            "period_end",
            "period_type",
            "basis",
        ],
        set_={
            "audited": stmt.excluded.audited,
            "revenue": stmt.excluded.revenue,
            "operating_profit": stmt.excluded.operating_profit,
            "net_profit": stmt.excluded.net_profit,
            "diluted_eps": stmt.excluded.diluted_eps,
            "total_equity": stmt.excluded.total_equity,
            "total_debt": stmt.excluded.total_debt,
            "as_of": stmt.excluded.as_of,
        },
    )
    await session.execute(stmt)
    return len(records)


async def _upsert_shareholding(
    session: AsyncSession, records: list[ShareholdingRecord]
) -> int:
    if not records:
        return 0
    insert = _dialect_session_insert(session, Shareholding)
    stmt = insert.values([asdict(record) for record in records])
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "quarter", "as_of"],
        set_={
            "promoted_holders": stmt.excluded.promoted_holders,
            "institutional_holders": stmt.excluded.institutional_holders,
            "public_holders": stmt.excluded.public_holders,
            "promoted_pct": stmt.excluded.promoted_pct,
            "institutional_pct": stmt.excluded.institutional_pct,
            "public_pct": stmt.excluded.public_pct,
        },
    )
    await session.execute(stmt)
    return len(records)


async def _insert_announcements(
    session: AsyncSession, records: list[AnnouncementRecord]
) -> int:
    if not records:
        return 0
    instrument_ids = sorted({record.instrument_id for record in records})
    dates = [record.announcement_date for record in records]
    existing_result = await session.execute(
        select(
            Announcements.instrument_id,
            Announcements.announcement_date,
            Announcements.title,
            Announcements.link,
        ).where(
            Announcements.instrument_id.in_(instrument_ids),
            Announcements.announcement_date >= min(dates),
            Announcements.announcement_date <= max(dates),
        )
    )
    existing = {
        (row[0], row[1], row[2], row[3])
        for row in existing_result.all()
    }
    new_records = [
        record
        for record in records
        if (
            record.instrument_id,
            record.announcement_date,
            record.title,
            record.link,
        )
        not in existing
    ]
    if new_records:
        session.add_all(
            [Announcements(**asdict(record)) for record in new_records]
        )
        await session.flush()
    return len(new_records)


async def _replace_index_constituents(
    session: AsyncSession,
    index_name: str,
    snapshot_date: date,
    records: list[IndexConstituentRecord],
) -> int:
    """Replace all constituents for one index at one snapshot date.

    Deletes existing rows for ``(index_name, snapshot_date)`` then inserts
    the new snapshot so removed constituents are not left behind.
    """
    await session.execute(
        delete(IndexConstituents).where(
            IndexConstituents.index_name == index_name,
            IndexConstituents.snapshot_date == snapshot_date,
        )
    )
    if not records:
        return 0
    session.add_all(
        [IndexConstituents(**asdict(record)) for record in records]
    )
    await session.flush()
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


async def _add_ledger_entry(    # noqa: PLR0913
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


def _base_result(    # noqa: PLR0913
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


async def _commit_fundamentals(    factory: SessionFactory,
    *,
    payload: FundamentalsPayload,
    force: bool,
    run_at: datetime,
) -> dict[str, Any]:
    periods = payload.statement_periods
    shareholdings = payload.shareholding
    announcements = payload.announcements
    checksum = _fundamentals_checksum(periods, shareholdings, announcements)
    async with factory() as session:
        latest = await _latest_ledger_row(session, "fundamentals")
        if (
            not force
            and latest is not None
            and latest.status in {"completed", "skipped"}
            and latest.checksum == checksum
        ):
            entries = await _add_ledger_entry(
                session,
                run_type="fundamentals",
                run_at=run_at,
                status="skipped",
                checksum=checksum,
                rows_affected=0,
            )
            await session.commit()
            result = _base_result(
                status="skipped",
                run_type="fundamentals",
                checksum=checksum,
                rows_affected=0,
                ledger_entries=entries,
                run_at=run_at,
            )
            result.update(
                statement_periods=0, shareholding=0, announcements=0
            )
            return result

        period_rows = await _upsert_statement_periods(session, periods)
        share_rows = await _upsert_shareholding(session, shareholdings)
        announcement_rows = await _insert_announcements(
            session, announcements
        )
        total_rows = period_rows + share_rows + announcement_rows
        entries = await _add_ledger_entry(
            session,
            run_type="fundamentals",
            run_at=run_at,
            status="completed",
            checksum=checksum,
            rows_affected=total_rows,
        )
        await session.commit()
        result = _base_result(
            status="completed",
            run_type="fundamentals",
            checksum=checksum,
            rows_affected=total_rows,
            ledger_entries=entries,
            run_at=run_at,
        )
        result.update(
            statement_periods=period_rows,
            shareholding=share_rows,
            announcements=announcement_rows,
        )
        return result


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


def run_corporate_actions(    # noqa: PLR0913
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


def _fundamentals_window(
    local_now: datetime,
    from_date: date | datetime | None,
    to_date: date | datetime | None,
) -> tuple[date, date]:
    if from_date is not None or to_date is not None:
        end_date = (
            _coerce_date(to_date, "to_date")
            if to_date is not None
            else local_now.date()
        )
        start_date = (
            _coerce_date(from_date, "from_date")
            if from_date is not None
            else end_date - timedelta(days=30)
        )
        if start_date > end_date:
            raise EodSyncError("from_date must be on or before to_date")
        return start_date, end_date
    end_date = local_now.date()
    return end_date - timedelta(days=30), end_date


def run_fundamentals(    # noqa: PLR0913
    *,
    force: bool = False,
    from_date: date | datetime | None = None,
    to_date: date | datetime | None = None,
    client: Any | None = None,
    session_factory: SessionFactory | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Sync NSE results, shareholding patterns, and announcements."""
    local_now = _normalize_now(now)
    _assert_off_hours(local_now)
    start_date, end_date = _fundamentals_window(
        local_now, from_date, to_date
    )
    if session_factory is None:
        _resolve_database_url()
    run_at = local_now.astimezone(timezone.utc)

    with tempfile.TemporaryDirectory(prefix="eod_sync_") as tmp:
        folder = Path(tmp)

        async def operation(
            factory: SessionFactory,
        ) -> tuple[dict[str, Any], list[str]]:
            async with factory() as session:
                result = await session.execute(
                    select(Instrument.instrument_id, Instrument.symbol).where(
                        Instrument.exchange == "NSE",
                        Instrument.active.is_(True),
                    )
                )
                known = {
                    str(instrument_id): str(symbol).strip().upper()
                    for instrument_id, symbol in result.all()
                }
            if known:
                if client is None:
                    with _open_nse_client(folder) as active_client:
                        payload = _fetch_fundamentals(
                            active_client, known, start_date, end_date
                        )
                else:
                    payload = _fetch_fundamentals(
                        client, known, start_date, end_date
                    )
            else:
                payload = FundamentalsPayload([], [], [])
            committed = await _commit_fundamentals(
                factory,
                payload=payload,
                force=force,
                run_at=run_at,
            )
            return committed, payload.warnings

        result, warnings = asyncio.run(
            _with_db(operation, session_factory)
        )

    result["from_date"] = start_date.isoformat()
    result["to_date"] = end_date.isoformat()
    result["source"] = SOURCE_NAME
    if warnings:
        result["warnings"] = warnings
    return result


def _resolve_index_constituents_params(
    indices: list[str] | None,
    snapshot_date: date | datetime | None,
    local_now: datetime,
) -> tuple[list[str], date]:
    if indices is None:
        indices = ["NIFTY 50"]
    indices = sorted({index.strip() for index in indices if index.strip()})
    if not indices:
        raise EodSyncError("at least one index name is required")
    if snapshot_date is not None:
        snap_date = _coerce_date(snapshot_date, "snapshot_date")
    else:
        snap_date = _latest_closed_trading_date(local_now)
    return indices, snap_date


async def _fetch_index_constituent_raw(
    known: dict[str, str],
    client: Any | None,
    folder: Path,
    indices: list[str],
) -> dict[str, list[Mapping[str, Any]]]:
    if known:
        if client is None:
            with _open_nse_client(folder) as active_client:
                return _fetch_all_index_constituents(active_client, indices)
        return _fetch_all_index_constituents(client, indices)
    return {index: [] for index in indices}


async def _replace_index_snapshots(
    session: AsyncSession,
    raw_by_index: dict[str, list[Mapping[str, Any]]],
    known: dict[str, str],
    snap_date: date,
) -> tuple[int, dict[str, int], list[IndexConstituentRecord]]:
    total_rows = 0
    per_index: dict[str, int] = {}
    all_records: list[IndexConstituentRecord] = []
    for index_name in sorted(raw_by_index):
        raw_rows = raw_by_index.get(index_name, [])
        records = normalize_index_constituents(
            raw_rows, set(known.keys()), snap_date
        )
        records = [
            record
            for record in records
            if record.constituent_symbol.upper() != index_name.upper()
        ]
        rows = await _replace_index_constituents(
            session, index_name, snap_date, records
        )
        total_rows += rows
        per_index[index_name] = rows
        all_records.extend(records)
    return total_rows, per_index, all_records


async def _commit_index_constituents_run(  # noqa: PLR0913
    session: AsyncSession,
    *,
    force: bool,
    run_at: datetime,
    checksum: str,
    total_rows: int,
    per_index: dict[str, int],
    indices: list[str],
    snap_date: date,
    warnings: list[str],
) -> tuple[dict[str, Any], list[str]]:
    latest = await _latest_ledger_row(session, "index_constituents")
    if (
        not force
        and latest is not None
        and latest.status in {"completed", "skipped"}
        and latest.checksum == checksum
    ):
        entries = await _add_ledger_entry(
            session,
            run_type="index_constituents",
            run_at=run_at,
            status="skipped",
            checksum=checksum,
            rows_affected=0,
        )
        await session.commit()
        result = _base_result(
            status="skipped",
            run_type="index_constituents",
            checksum=checksum,
            rows_affected=0,
            ledger_entries=entries,
            run_at=run_at,
        )
        result.update(
            indices=len(indices),
            snapshot_date=snap_date.isoformat(),
            rows_per_index=per_index,
        )
        return result, warnings
    entries = await _add_ledger_entry(
        session,
        run_type="index_constituents",
        run_at=run_at,
        status="completed",
        checksum=checksum,
        rows_affected=total_rows,
    )
    await session.commit()
    result = _base_result(
        status="completed",
        run_type="index_constituents",
        checksum=checksum,
        rows_affected=total_rows,
        ledger_entries=entries,
        run_at=run_at,
    )
    result.update(
        indices=len(indices),
        snapshot_date=snap_date.isoformat(),
        rows_per_index=per_index,
    )
    return result, warnings


def run_index_constituents(  # noqa: PLR0913
    *,
    force: bool = False,
    indices: list[str] | None = None,
    snapshot_date: date | datetime | None = None,
    client: Any | None = None,
    session_factory: SessionFactory | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Sync NSE point-in-time index constituent snapshots into ``index_constituents``.

    Defaults to ``["NIFTY 50"]`` and the latest closed trading date as the
    snapshot date. Each run replaces the snapshot for every requested index.
    """
    local_now = _normalize_now(now)
    _assert_off_hours(local_now)
    indices, snap_date = _resolve_index_constituents_params(
        indices, snapshot_date, local_now
    )
    if session_factory is None:
        _resolve_database_url()

    run_at = local_now.astimezone(timezone.utc)

    with tempfile.TemporaryDirectory(prefix="eod_sync_") as tmp:
        folder = Path(tmp)

        async def operation(
            factory: SessionFactory,
        ) -> tuple[dict[str, Any], list[str]]:
            warnings: list[str] = []
            async with factory() as session:
                known = {
                    str(instrument_id): str(symbol).strip().upper()
                    for instrument_id, symbol in (
                        await session.execute(
                            select(Instrument.instrument_id, Instrument.symbol).where(
                                Instrument.exchange == "NSE",
                                Instrument.active.is_(True),
                            )
                        )
                    ).all()
                }
            raw_by_index = await _fetch_index_constituent_raw(
                known, client, folder, indices
            )
            checksum = None
            total_rows = 0
            per_index: dict[str, int] = {}
            async with factory() as session:
                total_rows, per_index, all_records = await _replace_index_snapshots(
                    session, raw_by_index, known, snap_date
                )
                checksum = _index_constituents_checksum(all_records)
                result, warnings = await _commit_index_constituents_run(
                    session,
                    force=force,
                    run_at=run_at,
                    checksum=checksum,
                    total_rows=total_rows,
                    per_index=per_index,
                    indices=indices,
                    snap_date=snap_date,
                    warnings=warnings,
                )
            return result, warnings

        result, warnings = asyncio.run(
            _with_db(operation, session_factory)
        )

    result["source"] = SOURCE_NAME
    if warnings:
        result["warnings"] = warnings
    return result


async def _replace_instruments(
    session: AsyncSession,
    records: list[InstrumentRecord],
) -> int:
    """Replace instrument master data in ``instruments`` table.

    Deletes all existing instruments, then inserts the new snapshot so
    removed instruments are not left behind.
    """
    await session.execute(delete(Instrument))
    if not records:
        return 0
    session.add_all([Instrument(**asdict(record)) for record in records])
    await session.flush()
    return len(records)


async def _commit_instruments_run(
    session: AsyncSession,
    *,
    force: bool,
    run_at: datetime,
    checksum: str,
    total_rows: int,
) -> tuple[dict[str, Any], list[str]]:
    latest = await _latest_ledger_row(session, "instruments")
    if (
        not force
        and latest is not None
        and latest.status in {"completed", "skipped"}
        and latest.checksum == checksum
    ):
        entries = await _add_ledger_entry(
            session,
            run_type="instruments",
            run_at=run_at,
            status="skipped",
            checksum=checksum,
            rows_affected=0,
        )
        await session.commit()
        result = _base_result(
            status="skipped",
            run_type="instruments",
            checksum=checksum,
            rows_affected=0,
            ledger_entries=entries,
            run_at=run_at,
        )
        return result, []
    entries = await _add_ledger_entry(
        session,
        run_type="instruments",
        run_at=run_at,
        status="completed",
        checksum=checksum,
        rows_affected=total_rows,
    )
    await session.commit()
    result = _base_result(
        status="completed",
        run_type="instruments",
        checksum=checksum,
        rows_affected=total_rows,
        ledger_entries=entries,
        run_at=run_at,
    )
    return result, []


def run_load_instruments(
    *,
    force: bool = False,
    indices: list[str] | None = None,
    client: Any | None = None,
    session_factory: SessionFactory | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Sync NSE instrument master into ``instruments`` and ``provider_instruments``.

    Fetches instrument lists from multiple NSE endpoints (equity indices,
    F&O underlying, ETFs, SME, SGB), enriches each symbol with meta info
    (ISIN, sector, segment) via ``equity_meta_info``, and upserts into the
    instrument master tables.

    Defaults to ``["NIFTY 50", "NIFTY BANK", "NIFTY MIDCAP 100]`` indices.
    """
    local_now = _normalize_now(now)
    _assert_off_hours(local_now)
    if indices is None:
        indices = ["NIFTY 50", "NIFTY BANK", "NIFTY MIDCAP 100"]
    indices = sorted({index.strip() for index in indices if index.strip()})
    if not indices:
        raise EodSyncError("at least one index name is required")
    if session_factory is None:
        _resolve_database_url()

    run_at = local_now.astimezone(timezone.utc)

    with tempfile.TemporaryDirectory(prefix="eod_sync_") as tmp:
        folder = Path(tmp)

        async def operation(
            factory: SessionFactory,
        ) -> tuple[dict[str, Any], list[str]]:
            warnings: list[str] = []
            if client is None:
                with _open_nse_client(folder) as active_client:
                    raw_rows = _fetch_instrument_master(active_client)
            else:
                raw_rows = _fetch_instrument_master(client)

            records = normalize_instruments(raw_rows)
            checksum = _instruments_checksum(records)

            async with factory() as session:
                latest = await _latest_ledger_row(session, "instruments")
                if (
                    not force
                    and latest is not None
                    and latest.status in {"completed", "skipped"}
                    and latest.checksum == checksum
                ):
                    entries = await _add_ledger_entry(
                        session,
                        run_type="instruments",
                        run_at=run_at,
                        status="skipped",
                        checksum=checksum,
                        rows_affected=0,
                    )
                    await session.commit()
                    result = _base_result(
                        status="skipped",
                        run_type="instruments",
                        checksum=checksum,
                        rows_affected=0,
                        ledger_entries=entries,
                        run_at=run_at,
                    )
                    return result, warnings

                rows = await _replace_instruments(session, records)
                entries = await _add_ledger_entry(
                    session,
                    run_type="instruments",
                    run_at=run_at,
                    status="completed",
                    checksum=checksum,
                    rows_affected=rows,
                )
                await session.commit()
                result = _base_result(
                    status="completed",
                    run_type="instruments",
                    checksum=checksum,
                    rows_affected=rows,
                    ledger_entries=entries,
                    run_at=run_at,
                )
                return result, warnings

        result, warnings = asyncio.run(
            _with_db(operation, session_factory)
        )

    result["source"] = SOURCE_NAME
    result["indices"] = indices
    if warnings:
        result["warnings"] = warnings
    return result


def run_news_filings(  # noqa: PLR0913
    *,
    force: bool = False,
    from_date: date | datetime | None = None,
    to_date: date | datetime | None = None,
    dept_code: str | None = None,
    client: Any | None = None,
    session_factory: SessionFactory | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Sync NSE press releases and circulars into ``news_filings`` table.

    Fetches exchange-level news and circulars from NSE for the given date
    window, deduplicates by (headline, published_date, source), and
    idempotently upserts into ``news_filings`` with SHA-256 checksum
    gating via the sync ledger.
    """
    local_now = _normalize_now(now)
    _assert_off_hours(local_now)

    if from_date is not None or to_date is not None:
        end_date = _coerce_date(to_date, "to_date") if to_date else local_now.date()
        start_date = (
            _coerce_date(from_date, "from_date")
            if from_date
            else end_date - timedelta(days=7)
        )
        if start_date > end_date:
            raise EodSyncError("from_date must be on or before to_date")
    else:
        end_date = local_now.date()
        start_date = end_date - timedelta(days=7)

    if session_factory is None:
        _resolve_database_url()

    run_at = local_now.astimezone(timezone.utc)

    with tempfile.TemporaryDirectory(prefix="eod_sync_") as tmp:
        folder = Path(tmp)

        async def operation(
            factory: SessionFactory,
        ) -> tuple[dict[str, Any], list[str]]:
            warnings: list[str] = []
            if client is None:
                with _open_nse_client(folder) as active_client:
                    raw_rows = _fetch_news_filings(
                        active_client, start_date, end_date, dept_code
                    )
            else:
                raw_rows = _fetch_news_filings(
                    client, start_date, end_date, dept_code
                )

            records = normalize_news_filings(raw_rows)
            checksum = _news_filings_checksum(records)

            async with factory() as session:
                latest = await _latest_ledger_row(session, "news_filings")
                if (
                    not force
                    and latest is not None
                    and latest.status in {"completed", "skipped"}
                    and latest.checksum == checksum
                ):
                    entries = await _add_ledger_entry(
                        session,
                        run_type="news_filings",
                        run_at=run_at,
                        status="skipped",
                        checksum=checksum,
                        rows_affected=0,
                    )
                    await session.commit()
                    result = _base_result(
                        status="skipped",
                        run_type="news_filings",
                        checksum=checksum,
                        rows_affected=0,
                        ledger_entries=entries,
                        run_at=run_at,
                    )
                    return result, warnings

                rows = await _replace_news_filings(session, records)
                entries = await _add_ledger_entry(
                    session,
                    run_type="news_filings",
                    run_at=run_at,
                    status="completed",
                    checksum=checksum,
                    rows_affected=rows,
                )
                await session.commit()
                result = _base_result(
                    status="completed",
                    run_type="news_filings",
                    checksum=checksum,
                    rows_affected=rows,
                    ledger_entries=entries,
                    run_at=run_at,
                )
                return result, warnings

        result, warnings = asyncio.run(
            _with_db(operation, session_factory)
        )

    result["from_date"] = start_date.isoformat()
    result["to_date"] = end_date.isoformat()
    result["source"] = SOURCE_NAME
    if warnings:
        result["warnings"] = warnings
    return result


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
    "AnnouncementRecord",
    "CorporateActionRecord",
    "DeliveryData",
    "EodPriceRecord",
    "EodSyncError",
    "FundamentalsPayload",
    "IndexConstituentRecord",
    "InstrumentRecord",
    "NewsFilingsRecord",
    "ShareholdingRecord",
    "StatementPeriodRecord",
    "compute_config_checksum",
    "normalize_announcements",
    "normalize_corporate_actions",
    "normalize_index_constituents",
    "normalize_instruments",
    "normalize_news_filings",
    "normalize_shareholding",
    "normalize_statement_periods",
    "parse_bhavcopy_csv",
    "parse_corporate_action",
    "parse_delivery_csv",
    "run_corporate_actions",
    "run_eod_prices",
    "run_fundamentals",
    "run_index_constituents",
    "run_instruments",
    "run_news_filings",
    "verify_ledger",
]
