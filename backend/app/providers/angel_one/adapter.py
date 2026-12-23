"""Angel One SmartAPI adapter — normalisation, scrip cache, throttled history.

Runs only inside the ingestor. SmartAPI SDK imports are lazy so the adapter's
pure normalisers are testable without the optional SDK installed.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import re
import time
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.contracts.market import Candle, Tick
from app.core.calendar import IST, MarketCalendar, calendar
from app.providers.base import HistoricalDataProvider, MarketDataProvider

INTERVAL_MAP: dict[str, str] = {
    "1m": "ONE_MINUTE",
    "5m": "FIVE_MINUTE",
    "15m": "FIFTEEN_MINUTE",
    "30m": "THIRTY_MINUTE",
    "1h": "ONE_HOUR",
    "1d": "ONE_DAY",
}

_SERIES_SUFFIX = re.compile(r"-(EQ|BE|BZ|BL|IV|N[1-9])$")
_MAX_HISTORY_DAYS = 30
_DEFAULT_THROTTLE_RPS = 3.0
_MIN_CANDLE_FIELDS = 6


class AngelOneError(Exception):
    """Base Angel One adapter error."""


class AngelOneAuthError(AngelOneError):
    """Login/session failure (AUTH_EXPIRED or invalid credentials)."""


def paise_to_rupees(paise: object) -> Decimal:
    """Convert an integer paise amount to rupees with Decimal (never float)."""
    if isinstance(paise, bool) or paise is None:
        raise AngelOneError(f"Invalid paise value: {paise!r}")
    if isinstance(paise, Decimal):
        value = paise
    elif isinstance(paise, int):
        value = Decimal(paise)
    elif isinstance(paise, str):
        value = Decimal(paise.strip())
    else:
        raise AngelOneError(f"Unsupported paise value type: {type(paise).__name__}")
    return (value / Decimal(100)).quantize(Decimal("0.01"))


def ms_to_utc(value: object) -> datetime:
    """Convert Angel One epoch milliseconds to aware UTC (no utcfromtimestamp)."""
    if isinstance(value, bool) or value is None:
        raise AngelOneError(f"Invalid timestamp: {value!r}")
    try:
        if isinstance(value, Decimal):
            ms = int(value)
        elif isinstance(value, int):
            ms = value
        elif isinstance(value, str):
            ms = int(value.strip())
        else:
            raise AngelOneError(f"Unsupported timestamp type: {type(value).__name__}")
    except (TypeError, ValueError) as exc:
        raise AngelOneError(f"Invalid timestamp: {value!r}") from exc
    return datetime.fromtimestamp(ms // 1000, tz=timezone.utc) + timedelta(
        milliseconds=ms % 1000
    )


def parse_scrip_master(
    rows: Iterable[Mapping[str, Any]],
    *,
    exchange: str = "NSE",
) -> dict[str, str]:
    """Map Angel token -> canonical ``EXCHANGE:SYMBOL`` for equity rows."""
    exchange_upper = exchange.upper()
    mapping: dict[str, str] = {}
    for row in rows:
        token = str(row.get("token") or "").strip()
        raw_symbol = str(row.get("symbol") or "").strip().upper()
        exch_seg = str(row.get("exch_seg") or "").strip().upper()
        instrument_type = str(row.get("instrumenttype") or "").strip().upper()
        if not token or not raw_symbol or exch_seg != exchange_upper:
            continue
        if instrument_type not in {"", "EQ"}:
            continue
        symbol = _SERIES_SUFFIX.sub("", raw_symbol)
        if not re.fullmatch(r"[A-Z0-9&-]+", symbol):
            continue
        mapping[token] = f"{exchange_upper}:{symbol}"
    return mapping


class ScripMasterCache:
    """Atomic local cache for OpenAPIScripMaster.json."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def save(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._path.with_name(f".{self._path.name}.tmp")
        tmp_path.write_text(json.dumps(rows), encoding="utf-8")
        tmp_path.replace(self._path)

    def load(
        self,
        *,
        max_age: timedelta | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]] | None:
        if not self._path.exists():
            return None
        if max_age is not None:
            reference = now or datetime.now(timezone.utc)
            mtime = datetime.fromtimestamp(
                self._path.stat().st_mtime, tz=timezone.utc
            )
            if reference - mtime > max_age:
                return None
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, list):
            return None
        return [row for row in data if isinstance(row, dict)]


def normalize_tick(
    raw: Mapping[str, Any],
    token_to_instrument: Mapping[str, str],
) -> Tick:
    """Normalise one Angel One WS tick (paise -> Decimal, ms -> UTC)."""
    token = raw.get("token", raw.get("symboltoken", raw.get("symbol_token")))
    if token is None:
        raise AngelOneError("Angel tick missing token")
    instrument_id = token_to_instrument.get(str(token))
    if instrument_id is None:
        raise AngelOneError(f"Unmapped Angel token: {str(token)!r}")
    ltp_raw = raw.get("last_traded_price")
    if ltp_raw is None:
        raise AngelOneError("Angel tick missing last_traded_price")
    ts_raw = raw.get("exchange_timestamp")
    if ts_raw is None:
        raise AngelOneError("Angel tick missing exchange_timestamp")
    close_raw = raw.get("close_price")
    volume_raw = raw.get(
        "volume_trade_for_the_day", raw.get("volume", raw.get("vtt"))
    )
    exchange_ts = ms_to_utc(ts_raw)
    return Tick(
        instrument_id=instrument_id,
        ltp=paise_to_rupees(ltp_raw),
        prev_close=paise_to_rupees(close_raw) if close_raw is not None else None,
        cum_volume=int(volume_raw) if volume_raw is not None else None,
        exchange_ts=exchange_ts,
        received_ts=datetime.now(timezone.utc),
    )


def parse_ws_message(
    message: object,
    token_to_instrument: Mapping[str, str],
) -> list[Tick]:
    """Parse an Angel SmartWebSocketV2 on_data payload into Ticks."""
    if isinstance(message, bytes):
        try:
            decoded: object = json.loads(message.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AngelOneError("Invalid Angel WS message bytes") from exc
    elif isinstance(message, str):
        try:
            decoded = json.loads(message)
        except json.JSONDecodeError as exc:
            raise AngelOneError("Invalid Angel WS JSON") from exc
    else:
        decoded = message

    if isinstance(decoded, Mapping):
        entries: Sequence[object] = [decoded]
    elif isinstance(decoded, list):
        entries = decoded
    else:
        raise AngelOneError("Angel WS message is not an object or list")

    ticks: list[Tick] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        ticks.append(normalize_tick(entry, token_to_instrument))
    return ticks


def plan_history_windows(
    start: datetime,
    end: datetime,
    *,
    max_days: int = _MAX_HISTORY_DAYS,
) -> list[tuple[datetime, datetime]]:
    """Split [start, end] into windows of at most ``max_days`` (inclusive)."""
    if max_days <= 0:
        raise ValueError("max_days must be > 0")
    if start.tzinfo is None:
        start = start.replace(tzinfo=IST)
    if end.tzinfo is None:
        end = end.replace(tzinfo=IST)
    if start > end:
        raise ValueError("start must be on or before end")
    step = timedelta(days=max_days)
    windows: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor <= end:
        window_end = min(cursor + step, end)
        windows.append((cursor, window_end))
        cursor = window_end + timedelta(seconds=1)
    return windows


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AngelOneProvider(MarketDataProvider, HistoricalDataProvider):
    """Angel One SmartAPI adapter using lazy SDK imports and thread bridge."""

    source = "angel_one"

    @classmethod
    def from_settings(
        cls,
        settings_obj: Any,
        instrument_map: Mapping[str, str],
    ) -> AngelOneProvider:
        """Build from app settings without exposing credentials to callers."""
        return cls(
            api_key=str(settings_obj.ANGEL_API_KEY),
            client_code=str(settings_obj.ANGEL_CLIENT_CODE),
            mpin=str(settings_obj.ANGEL_MPIN),
            totp_secret=str(settings_obj.ANGEL_TOTP_SECRET),
            instrument_map=instrument_map,
        )

    def __init__(  # noqa: PLR0913
        self,
        *,
        api_key: str,
        client_code: str,
        mpin: str,
        totp_secret: str,
        instrument_map: Mapping[str, str],
        throttle_rps: float = _DEFAULT_THROTTLE_RPS,
        calendar_obj: MarketCalendar = calendar,
        now_fn: Callable[[], datetime] = _utcnow,
        exchange_type: int = 1,
    ) -> None:
        if throttle_rps <= 0:
            raise ValueError("throttle_rps must be > 0")
        self._api_key = api_key
        self._client_code = client_code
        self._mpin = mpin
        self._totp_secret = totp_secret
        self._instrument_map = dict(instrument_map)
        self._reverse_map = {
            canonical: token for token, canonical in self._instrument_map.items()
        }
        self._min_interval = 1.0 / throttle_rps
        self._last_request_at = 0.0
        self._calendar = calendar_obj
        self._now = now_fn
        self._exchange_type = exchange_type
        self._smart: Any = None
        self._auth_token = ""
        self._feed_token = ""

    def provider_instruments(self) -> dict[str, str]:
        return dict(self._instrument_map)

    async def is_market_open(self) -> bool:
        now_ist = self._now().astimezone(IST)
        return self._calendar.is_trading_day(
            now_ist.date()
        ) and self._calendar.is_continuous_session(now_ist)

    def _import_sdk(self) -> tuple[Any, Any]:
        try:
            smart_mod = importlib.import_module("SmartApi")
            ws_mod = importlib.import_module("smartapi.smartWebSocketV2")
        except ImportError as exc:
            raise AngelOneError(
                "smartapi-python is not installed; install backend requirements"
            ) from exc
        return smart_mod.SmartConnect, ws_mod.SmartWebSocketV2

    def _login_sync(self) -> Any:
        smart_cls, _ = self._import_sdk()
        try:
            pyotp = importlib.import_module("pyotp")
        except ImportError as exc:
            raise AngelOneError("pyotp is not installed") from exc
        smart = smart_cls(api_key=self._api_key)
        try:
            session = smart.generateSession(
                self._client_code, self._mpin, pyotp.TOTP(self._totp_secret).now()
            )
        except Exception as exc:
            raise AngelOneAuthError("AUTH_EXPIRED: Angel One login failed") from exc
        if not isinstance(session, Mapping) or not session.get("status"):
            raise AngelOneAuthError("AUTH_EXPIRED: Angel One login rejected")
        data = session.get("data")
        if not isinstance(data, Mapping) or not data.get("jwtToken"):
            raise AngelOneAuthError("AUTH_EXPIRED: Angel One session missing token")
        feed_token = smart.getfeedToken()
        if not feed_token:
            raise AngelOneAuthError("AUTH_EXPIRED: Angel One feed token missing")
        self._smart = smart
        self._auth_token = str(data["jwtToken"])
        self._feed_token = str(feed_token)
        return smart

    async def _ensure_login(self) -> Any:
        if self._smart is None:
            return await asyncio.to_thread(self._login_sync)
        return self._smart

    async def _throttle(self) -> None:
        now = time.monotonic()
        wait = self._min_interval - (now - self._last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request_at = time.monotonic()

    async def ticks(self) -> AsyncIterator[Tick]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Tick] = asyncio.Queue()
        await self._ensure_login()
        _, ws_cls = self._import_sdk()
        ws = ws_cls(
            self._auth_token,
            self._api_key,
            self._client_code,
            self._feed_token,
        )

        def on_open(_ws: Any) -> None:
            tokens = list(self._instrument_map)
            token_list = [{"exchangeType": self._exchange_type, "tokens": tokens}]
            ws.subscribe("market-terminal", 1, token_list)

        def on_data(_ws: Any, message: Any) -> None:
            try:
                ticks = parse_ws_message(message, self._instrument_map)
            except AngelOneError:
                return
            for tick in ticks:
                loop.call_soon_threadsafe(queue.put_nowait, tick)

        def on_error(_ws: Any, *args: Any) -> None:
            return None

        def on_close(_ws: Any, *args: Any) -> None:
            return None

        ws.on_open = on_open
        ws.on_data = on_data
        ws.on_error = on_error
        ws.on_close = on_close
        connect_future = loop.run_in_executor(None, ws.connect)
        try:
            while True:
                yield await queue.get()
        finally:
            with contextlib.suppress(Exception):
                ws.close_connection()
            connect_future.cancel()

    async def get_candles(
        self,
        instrument_id: str,
        interval: str,
        start: datetime,
        end: datetime,
    ) -> list[Candle]:
        if interval not in INTERVAL_MAP:
            raise ValueError(f"Unsupported Angel One interval: {interval!r}")
        token = self._reverse_map.get(instrument_id)
        if token is None:
            raise AngelOneError(f"No Angel token mapped for {instrument_id}")
        smart = await self._ensure_login()
        start_ist = (
            start.replace(tzinfo=IST) if start.tzinfo is None else start.astimezone(IST)
        )
        end_ist = end.replace(tzinfo=IST) if end.tzinfo is None else end.astimezone(IST)
        start_utc = start_ist.astimezone(timezone.utc)
        end_utc = end_ist.astimezone(timezone.utc)

        by_time: dict[datetime, Candle] = {}
        for window_start, window_end in plan_history_windows(start_ist, end_ist):
            await self._throttle()
            params = {
                "exchange": instrument_id.split(":")[0],
                "symboltoken": token,
                "interval": INTERVAL_MAP[interval],
                "fromdate": window_start.strftime("%Y-%m-%d %H:%M"),
                "todate": window_end.strftime("%Y-%m-%d %H:%M"),
            }
            response = await asyncio.to_thread(smart.getCandleData, params)
            rows = _candle_rows(response)
            for row in rows:
                candle = _parse_candle_row(row, instrument_id)
                if start_utc <= candle.time <= end_utc:
                    by_time[candle.time] = candle
        return [by_time[key] for key in sorted(by_time)]


def _candle_rows(response: object) -> list[object]:
    if not isinstance(response, Mapping):
        raise AngelOneError("Angel candle response is malformed")
    if response.get("status") is False:
        raise AngelOneError("Angel candle request failed")
    rows = response.get("data")
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise AngelOneError("Angel candle data is malformed")
    return list(rows)


def _parse_candle_row(row: object, instrument_id: str) -> Candle:
    if not isinstance(row, (list, tuple)) or len(row) < _MIN_CANDLE_FIELDS:
        raise AngelOneError("Angel candle row is malformed")
    ts_raw = row[0]
    if isinstance(ts_raw, str):
        ts = datetime.strptime(ts_raw, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    elif isinstance(ts_raw, datetime):
        ts = ts_raw if ts_raw.tzinfo else ts_raw.replace(tzinfo=IST)
    else:
        raise AngelOneError("Angel candle timestamp is malformed")
    return Candle(
        instrument_id=instrument_id,
        time=ts.astimezone(timezone.utc),
        open=_price_decimal(row[1]),
        high=_price_decimal(row[2]),
        low=_price_decimal(row[3]),
        close=_price_decimal(row[4]),
        volume=int(row[5]) if row[5] is not None else 0,
    )


def _price_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or value is None:
        raise AngelOneError(f"Invalid Angel price: {value!r}")
    if isinstance(value, (int, str, float)):
        return Decimal(str(value))
    raise AngelOneError(f"Unsupported Angel price type: {type(value).__name__}")
