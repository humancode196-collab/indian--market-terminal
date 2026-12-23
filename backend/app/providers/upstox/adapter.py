"""Upstox API v3 adapter — quotes, historical candles, token expiry, throttling.

Broker credentials/tokens stay inside this module (injected from settings).
All prices are converted to ``Decimal``; timestamps are emitted in UTC.
"""

from __future__ import annotations

import asyncio
import base64
import calendar as pycalendar
import json
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from datetime import time as dt_time
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx

from app.contracts.market import Candle, Tick
from app.core.calendar import IST, MarketCalendar, calendar
from app.providers.base import HistoricalDataProvider, MarketDataProvider

BASE_URL = "https://api.upstox.com"
TOKEN_EXPIRY_IST = dt_time(3, 30, 0)
LTP_BATCH_SIZE = 500
_JWT_PARTS = 3
_MIN_CANDLE_FIELDS = 6
HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403
HTTP_TOO_MANY_REQUESTS = 429
HTTP_ERROR_THRESHOLD = 400

# interval -> (upstox unit, interval number, max chunk granularity)
INTERVAL_SPEC: dict[str, tuple[str, int, str]] = {
    "1m": ("minutes", 1, "month"),
    "5m": ("minutes", 5, "month"),
    "15m": ("minutes", 15, "month"),
    "30m": ("minutes", 30, "quarter"),
    "1h": ("hours", 1, "quarter"),
    "4h": ("hours", 4, "quarter"),
    "1d": ("days", 1, "decade"),
    "1w": ("weeks", 1, "none"),
    "1M": ("months", 1, "none"),
}

# Upstox V3 history availability (from official docs).
_HISTORY_START = {
    "minutes": date(2022, 1, 1),
    "hours": date(2022, 1, 1),
    "days": date(2000, 1, 1),
    "weeks": date(2000, 1, 1),
    "months": date(2000, 1, 1),
}


class UpstoxError(Exception):
    """Base adapter error."""


class UpstoxAuthError(UpstoxError):
    """Token missing/expired or rejected (401/403)."""


class UpstoxRateLimitError(UpstoxError):
    """Broker returned HTTP 429."""


class UpstoxDataError(UpstoxError):
    """Malformed or unmapped broker payload."""


class UpstoxFeedError(UpstoxError):
    """Unsupported or invalid live-feed frame."""


# ---- token expiry (daily 03:30 IST) -----------------------------------------


def next_token_expiry(issued_at: datetime) -> datetime:
    """Return the next 03:30 IST expiry for a token issued at ``issued_at``."""
    if issued_at.tzinfo is None:
        issued_at = issued_at.replace(tzinfo=IST)
    ist = issued_at.astimezone(IST)
    expiry_day = ist.date()
    if (ist.hour, ist.minute, ist.second) >= (3, 30, 0):
        expiry_day += timedelta(days=1)
    return datetime.combine(expiry_day, TOKEN_EXPIRY_IST, tzinfo=IST)


def token_expiry(token: str, issued_at: datetime | None = None) -> datetime | None:
    """Best-effort expiry from JWT ``exp``; else daily 03:30 IST from issued_at."""
    parts = token.split(".")
    if len(parts) == _JWT_PARTS:
        try:
            padded = parts[1] + "=" * (-len(parts[1]) % 4)
            payload = json.loads(
                base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
            )
            exp = payload.get("exp")
            if isinstance(exp, (int, float)) and not isinstance(exp, bool):
                return datetime.fromtimestamp(exp, tz=timezone.utc)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            pass
    if issued_at is not None:
        return next_token_expiry(issued_at)
    return None


def is_token_expired(
    token: str,
    now: datetime,
    issued_at: datetime | None = None,
) -> bool:
    if not token:
        return True
    expiry = token_expiry(token, issued_at)
    if expiry is None:
        return False
    return now >= expiry


# ---- rate limiting: 50/s, 500/min, 2,000/30 min ------------------------------


async def _default_sleep(delay: float) -> None:
    await asyncio.sleep(delay)


class RateLimiter:
    """Client-side sliding-window limiter for Upstox request budgets."""

    DEFAULT_LIMITS: tuple[tuple[float, int], ...] = (
        (1.0, 50),
        (60.0, 500),
        (1800.0, 2000),
    )

    def __init__(
        self,
        limits: Sequence[tuple[float, int]] = DEFAULT_LIMITS,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = _default_sleep,
    ) -> None:
        if not limits:
            raise ValueError("at least one rate limit is required")
        self._limits = tuple(limits)
        self._clock = clock
        self._sleep = sleep
        self._events: deque[float] = deque()
        self._max_window = max(window for window, _ in self._limits)

    async def acquire(self) -> None:
        while True:
            now = self._clock()
            while self._events and self._events[0] <= now - self._max_window:
                self._events.popleft()
            wait = 0.0
            for window, limit in self._limits:
                in_window = [t for t in self._events if now - t < window]
                if len(in_window) >= limit:
                    wait = max(wait, window - (now - in_window[0]))
            if wait <= 0:
                self._events.append(now)
                return
            await self._sleep(wait)


# ---- historical candle chunking (V3 limits) ---------------------------------


def _chunk_boundary(cursor: date, granularity: str) -> date:
    if granularity == "month":
        last_day = pycalendar.monthrange(cursor.year, cursor.month)[1]
        return date(cursor.year, cursor.month, last_day)
    if granularity == "quarter":
        quarter_end_month = ((cursor.month - 1) // 3 + 1) * 3
        last_day = pycalendar.monthrange(cursor.year, quarter_end_month)[1]
        return date(cursor.year, quarter_end_month, last_day)
    if granularity == "decade":
        return date((cursor.year // 10 + 1) * 10 - 1, 12, 31)
    return cursor


def plan_candle_chunks(
    interval: str, start: date, end: date
) -> list[tuple[date, date]]:
    """Split ``[start, end]`` into V3-valid request chunks, oldest first."""
    if interval not in INTERVAL_SPEC:
        raise ValueError(f"Unsupported Upstox interval: {interval!r}")
    if start > end:
        raise ValueError("start date must be on or before end date")
    unit, _, granularity = INTERVAL_SPEC[interval]
    earliest = _HISTORY_START[unit]
    if start < earliest:
        raise ValueError(
            f"Upstox {unit} history is only available from {earliest.isoformat()}"
        )

    chunks: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        boundary = (
            end if granularity == "none" else _chunk_boundary(cursor, granularity)
        )
        chunk_end = min(boundary, end)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


# ---- payload normalisation ---------------------------------------------------


def _to_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or value is None:
        raise UpstoxDataError(f"Invalid price value: {value!r}")
    if isinstance(value, (int, str, float)):
        return Decimal(str(value))
    raise UpstoxDataError(f"Unsupported price value type: {type(value).__name__}")


def ms_to_utc(value: object) -> datetime:
    """Convert epoch milliseconds (int/str/Decimal) to an aware UTC datetime."""
    if isinstance(value, bool) or value is None:
        raise UpstoxDataError(f"Invalid millisecond timestamp: {value!r}")
    try:
        if isinstance(value, Decimal):
            ms = int(value)
        elif isinstance(value, int):
            ms = value
        elif isinstance(value, str):
            ms = int(value.strip())
        else:
            raise UpstoxDataError(
                f"Unsupported timestamp type: {type(value).__name__}"
            )
    except (TypeError, ValueError) as exc:
        raise UpstoxDataError(f"Invalid millisecond timestamp: {value!r}") from exc
    return datetime.fromtimestamp(ms // 1000, tz=timezone.utc) + timedelta(
        milliseconds=ms % 1000
    )


def _resolve_token(
    token: str, key: str, token_to_instrument: Mapping[str, str]
) -> str:
    for candidate in (token, key, key.replace(":", "|")):
        mapped = token_to_instrument.get(candidate)
        if mapped is not None:
            return mapped
    raise UpstoxDataError(f"Unmapped Upstox instrument token: {token or key!r}")


def parse_ltp_response(
    payload: Mapping[str, Any],
    token_to_instrument: Mapping[str, str],
    received_ts: datetime,
) -> list[Tick]:
    """Normalise a ``/v3/market-quote/ltp`` response into canonical Ticks."""
    if payload.get("status") != "success":
        raise UpstoxDataError("Upstox LTP response was not successful")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise UpstoxDataError("Upstox LTP response missing data object")

    ticks: list[Tick] = []
    for key, item in data.items():
        if not isinstance(item, Mapping):
            raise UpstoxDataError("Upstox LTP entry is not an object")
        token = str(item.get("instrument_token") or key)
        instrument_id = _resolve_token(token, str(key), token_to_instrument)
        cp = item.get("cp")
        volume = item.get("volume")
        ticks.append(
            Tick(
                instrument_id=instrument_id,
                ltp=_to_decimal(item.get("last_price")),
                prev_close=_to_decimal(cp) if cp is not None else None,
                cum_volume=int(volume) if volume is not None else None,
                exchange_ts=received_ts,
                received_ts=received_ts,
            )
        )
    return ticks


def parse_candle_response(
    payload: Mapping[str, Any], instrument_id: str
) -> list[Candle]:
    """Normalise a V3 historical-candle response to UTC, ascending Candles."""
    if payload.get("status") != "success":
        raise UpstoxDataError("Upstox candle response was not successful")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise UpstoxDataError("Upstox candle response missing data object")
    rows = data.get("candles")
    if not isinstance(rows, list):
        raise UpstoxDataError("Upstox candle response missing candles list")

    by_time: dict[datetime, Candle] = {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < _MIN_CANDLE_FIELDS:
            raise UpstoxDataError("Upstox candle row is malformed")
        raw_ts = row[0]
        if isinstance(raw_ts, str):
            ts = datetime.fromisoformat(raw_ts)
        elif isinstance(raw_ts, datetime):
            ts = raw_ts
        else:
            raise UpstoxDataError("Upstox candle timestamp is malformed")
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=IST)
        ts_utc = ts.astimezone(timezone.utc)
        volume = row[5]
        by_time[ts_utc] = Candle(
            instrument_id=instrument_id,
            time=ts_utc,
            open=_to_decimal(row[1]),
            high=_to_decimal(row[2]),
            low=_to_decimal(row[3]),
            close=_to_decimal(row[4]),
            volume=int(volume) if volume is not None else 0,
        )
    return [by_time[key] for key in sorted(by_time)]


def _extract_ltpc(feed: Mapping[str, Any]) -> Mapping[str, Any] | None:
    ltpc = feed.get("ltpc")
    if ltpc is None:
        first_level = feed.get("firstLevelWithGreeks")
        if isinstance(first_level, Mapping):
            ltpc = first_level.get("ltpc")
    return ltpc if isinstance(ltpc, Mapping) else None


def _tick_from_feed(
    token: str,
    feed: Mapping[str, Any],
    token_to_instrument: Mapping[str, str],
    received_ts: datetime,
) -> Tick | None:
    ltpc = _extract_ltpc(feed)
    if ltpc is None or ltpc.get("ltp") is None:
        return None
    instrument_id = token_to_instrument.get(token)
    if instrument_id is None:
        return None
    ltt = ltpc.get("ltt")
    exchange_ts = ms_to_utc(ltt) if ltt is not None else received_ts
    cp = ltpc.get("cp")
    vtt = None
    first_level = feed.get("firstLevelWithGreeks")
    if isinstance(first_level, Mapping) and first_level.get("vtt") is not None:
        vtt = int(str(first_level["vtt"]))
    elif feed.get("vtt") is not None:
        vtt = int(str(feed["vtt"]))
    return Tick(
        instrument_id=instrument_id,
        ltp=_to_decimal(ltpc.get("ltp")),
        prev_close=_to_decimal(cp) if cp is not None else None,
        cum_volume=vtt,
        exchange_ts=exchange_ts,
        received_ts=received_ts,
    )


def parse_live_feed_frame(
    frame: bytes | str,
    token_to_instrument: Mapping[str, str],
) -> list[Tick]:
    """Parse a JSON live-feed frame into Ticks.

    Upstox Market Data Feed V3 sends binary Protobuf frames in production; those
    require the upstream ``.proto`` decoder and raise ``UpstoxFeedError`` here
    rather than guessing field numbers. JSON feed frames (recorded/replay) are
    normalised deterministically.
    """
    if isinstance(frame, bytes):
        try:
            text = frame.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UpstoxFeedError(
                "Binary Protobuf market-data feed frames are not supported; "
                "use REST LTP polling or decode with Upstox's proto schema"
            ) from exc
    else:
        text = frame
    try:
        payload = json.loads(text, parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise UpstoxFeedError("Invalid JSON live-feed frame") from exc
    if not isinstance(payload, Mapping):
        raise UpstoxFeedError("Live-feed frame is not an object")
    if payload.get("type") == "market_info":
        return []
    if payload.get("type") != "live_feed":
        raise UpstoxFeedError(f"Unknown feed frame type: {payload.get('type')!r}")

    feeds = payload.get("feeds")
    if not isinstance(feeds, Mapping):
        raise UpstoxFeedError("Live-feed frame missing feeds")
    received_ts = ms_to_utc(payload.get("currentTs", 0))

    ticks: list[Tick] = []
    for token, feed in feeds.items():
        if not isinstance(feed, Mapping):
            continue
        tick = _tick_from_feed(str(token), feed, token_to_instrument, received_ts)
        if tick is not None:
            ticks.append(tick)
    return ticks


def subscribe_message(
    guid: str,
    instrument_keys: Sequence[str],
    *,
    mode: str = "ltpc",
) -> bytes:
    """Build the binary JSON subscription message for Market Data Feed V3."""
    return json.dumps(
        {
            "guid": guid,
            "method": "sub",
            "data": {"mode": mode, "instrumentKeys": list(instrument_keys)},
        }
    ).encode("utf-8")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UpstoxProvider(MarketDataProvider, HistoricalDataProvider):
    """Live Upstox adapter: REST LTP polling ticks + V3 historical candles."""

    source = "upstox"

    @classmethod
    def from_settings(
        cls,
        settings_obj: Any,
        instrument_map: Mapping[str, str],
    ) -> UpstoxProvider:
        """Build from app settings without exposing the token to callers."""
        return cls(
            access_token=str(settings_obj.UPSTOX_ACCESS_TOKEN),
            instrument_map=instrument_map,
        )

    def __init__(  # noqa: PLR0913
        self,
        *,
        access_token: str,
        instrument_map: Mapping[str, str],
        http_client: httpx.AsyncClient | None = None,
        rate_limiter: RateLimiter | None = None,
        poll_interval: float = 1.0,
        token_issued_at: datetime | None = None,
        base_url: str = BASE_URL,
        calendar_obj: MarketCalendar = calendar,
        now_fn: Callable[[], datetime] = _utcnow,
    ) -> None:
        if poll_interval <= 0:
            raise ValueError("poll_interval must be > 0")
        self._access_token = access_token
        self._instrument_map = dict(instrument_map)
        self._reverse_map = {
            canonical: token for token, canonical in self._instrument_map.items()
        }
        self._client = http_client
        self._owns_client = http_client is None
        self._limiter = rate_limiter or RateLimiter()
        self._poll_interval = poll_interval
        self._token_issued_at = token_issued_at
        self._base_url = base_url.rstrip("/")
        self._calendar = calendar_obj
        self._now = now_fn

    def provider_instruments(self) -> dict[str, str]:
        return dict(self._instrument_map)

    async def is_market_open(self) -> bool:
        now_ist = self._now().astimezone(IST)
        return self._calendar.is_trading_day(
            now_ist.date()
        ) and self._calendar.is_continuous_session(now_ist)

    def _check_token(self) -> None:
        if not self._access_token:
            raise UpstoxAuthError("AUTH_EXPIRED: UPSTOX_ACCESS_TOKEN is not set")
        if is_token_expired(
            self._access_token, self._now(), self._token_issued_at
        ):
            raise UpstoxAuthError(
                "AUTH_EXPIRED: Upstox token expired (daily 03:30 IST expiry)"
            )

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._access_token}",
        }

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=15.0)
        return self._client

    async def _get_json(
        self,
        path: str,
        params: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        self._check_token()
        await self._limiter.acquire()
        client = await self._get_client()
        try:
            response = await client.get(
                f"{self._base_url}{path}",
                params=params,
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            raise UpstoxError(
                f"Upstox request failed ({type(exc).__name__})"
            ) from exc
        if response.status_code in (HTTP_UNAUTHORIZED, HTTP_FORBIDDEN):
            raise UpstoxAuthError(
                "AUTH_EXPIRED: Upstox rejected the access token"
            )
        if response.status_code == HTTP_TOO_MANY_REQUESTS:
            raise UpstoxRateLimitError("Upstox rate limit exceeded (HTTP 429)")
        if response.status_code >= HTTP_ERROR_THRESHOLD:
            raise UpstoxError(f"Upstox HTTP {response.status_code}")
        try:
            parsed = json.loads(response.text, parse_float=Decimal)
        except ValueError as exc:
            raise UpstoxDataError("Upstox returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise UpstoxDataError("Upstox response is not a JSON object")
        return parsed

    async def get_ltp_quotes(self) -> list[Tick]:
        """Fetch batched LTP quotes for every mapped instrument."""
        if not self._instrument_map:
            raise UpstoxDataError("No Upstox instrument mapping configured")
        tokens = list(self._instrument_map)
        received_ts = self._now()
        ticks: list[Tick] = []
        for offset in range(0, len(tokens), LTP_BATCH_SIZE):
            batch = tokens[offset : offset + LTP_BATCH_SIZE]
            payload = await self._get_json(
                "/v3/market-quote/ltp",
                params={"instrument_key": ",".join(batch)},
            )
            ticks.extend(
                parse_ltp_response(payload, self._instrument_map, received_ts)
            )
        return ticks

    async def ticks(self) -> AsyncIterator[Tick]:
        while True:
            for tick in await self.get_ltp_quotes():
                yield tick
            await asyncio.sleep(self._poll_interval)

    async def get_candles(
        self,
        instrument_id: str,
        interval: str,
        start: datetime,
        end: datetime,
    ) -> list[Candle]:
        token = self._reverse_map.get(instrument_id)
        if token is None:
            raise UpstoxDataError(f"No Upstox token mapped for {instrument_id}")
        if interval not in INTERVAL_SPEC:
            raise ValueError(f"Unsupported Upstox interval: {interval!r}")
        unit, interval_num, _ = INTERVAL_SPEC[interval]
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        if start > end:
            raise ValueError("start must be on or before end")

        start_ist = start.astimezone(IST)
        end_ist = end.astimezone(IST)
        chunks = plan_candle_chunks(interval, start_ist.date(), end_ist.date())
        encoded_key = quote(token, safe="")
        by_time: dict[datetime, Candle] = {}
        for from_date, to_date in chunks:
            payload = await self._get_json(
                f"/v3/historical-candle/{encoded_key}/{unit}/{interval_num}/"
                f"{to_date.isoformat()}/{from_date.isoformat()}"
            )
            for candle in parse_candle_response(payload, instrument_id):
                if start <= candle.time <= end:
                    by_time[candle.time] = candle
        return [by_time[key] for key in sorted(by_time)]

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
