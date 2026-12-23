"""M8 provider contract, normalisation, and mode-isolation tests."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.contracts.market import Candle, Tick
from app.core.calendar import IST
from app.core.settings import ModeIsolationError, Settings
from app.db.models import ProviderInstrument
from app.ingestor.main import provider_for_mode
from app.providers.angel_one import (
    AngelOneError,
    AngelOneProvider,
    ScripMasterCache,
    ms_to_utc,
    normalize_tick,
    paise_to_rupees,
    parse_scrip_master,
    parse_ws_message,
    plan_history_windows,
)
from app.providers.mock_market import MockTickProvider
from app.providers.replay_market import ReplayProvider
from app.providers.upstox import (
    RateLimiter,
    UpstoxAuthError,
    UpstoxFeedError,
    UpstoxProvider,
    UpstoxRateLimitError,
    next_token_expiry,
    parse_candle_response,
    parse_live_feed_frame,
    parse_ltp_response,
    plan_candle_chunks,
    token_expiry,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
NOW = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
UPSTOX_MAP = {"NSE_EQ|INE002A01018": "NSE:RELIANCE"}


async def _collect(provider: Any, count: int) -> list[Tick]:
    ticks: list[Tick] = []
    async for tick in provider.ticks():
        ticks.append(tick)
        if len(ticks) >= count:
            break
    return ticks


def _replay_ticks() -> list[Tick]:
    provider = ReplayProvider(FIXTURES / "recorded_ticks.jsonl")
    return asyncio.run(_collect(provider, 3))


def test_replay_provider_is_deterministic() -> None:
    first = [t.model_dump() for t in _replay_ticks()]
    second = [t.model_dump() for t in _replay_ticks()]
    assert first == second
    assert [t["instrument_id"] for t in first] == [
        "NSE:RELIANCE",
        "NSE:TCS",
        "NSE:RELIANCE",
    ]
    assert first[2]["ltp"] == Decimal("2901.00")


def test_replay_provider_maps_instruments() -> None:
    provider = ReplayProvider(FIXTURES / "recorded_ticks.jsonl")
    assert provider.provider_instruments() == {
        "NSE:RELIANCE": "NSE:RELIANCE",
        "NSE:TCS": "NSE:TCS",
    }


def test_replay_provider_rejects_malformed_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not-json}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON"):
        ReplayProvider(bad)


def test_mock_provider_instruments_mapping() -> None:
    provider = MockTickProvider(seed=42)
    mapping = provider.provider_instruments()
    assert mapping["NSE:RELIANCE"] == "NSE:RELIANCE"
    assert provider.canonical_for_token("NSE:TCS") == "NSE:TCS"


def test_upstox_token_expiry_ist_boundary() -> None:
    before = datetime(2026, 12, 23, 2, 0, tzinfo=IST)
    after = datetime(2026, 12, 23, 4, 0, tzinfo=IST)
    assert next_token_expiry(before) == datetime(
        2026, 12, 23, 3, 30, tzinfo=IST
    )
    assert next_token_expiry(after) == datetime(
        2026, 12, 24, 3, 30, tzinfo=IST
    )


def test_upstox_token_expiry_from_jwt() -> None:
    import base64

    payload = base64.urlsafe_b64encode(
        json.dumps({"exp": 1798000000}).encode("utf-8")
    ).decode("ascii").rstrip("=")
    token = f"header.{payload}.sig"
    expiry = token_expiry(token)
    assert expiry == datetime.fromtimestamp(1798000000, tz=timezone.utc)
    assert token_expiry("opaque", datetime(2026, 12, 23, 4, 0, tzinfo=IST)) == (
        datetime(2026, 12, 24, 3, 30, tzinfo=IST)
    )


def test_rate_limiter_waits_for_window() -> None:
    now = [0.0]
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        now[0] += delay

    limiter = RateLimiter(((1.0, 2),), clock=lambda: now[0], sleep=fake_sleep)

    async def scenario() -> None:
        await limiter.acquire()
        await limiter.acquire()
        await limiter.acquire()

    asyncio.run(scenario())
    assert sleeps == [pytest.approx(1.0)]
    assert now[0] >= 1.0


def test_rate_limiter_default_budgets() -> None:
    limiter = RateLimiter()
    assert limiter.DEFAULT_LIMITS == ((1.0, 50), (60.0, 500), (1800.0, 2000))


def test_plan_candle_chunks_minutes_are_monthly() -> None:
    chunks = plan_candle_chunks("1m", date(2026, 1, 15), date(2026, 4, 10))
    assert chunks == [
        (date(2026, 1, 15), date(2026, 1, 31)),
        (date(2026, 2, 1), date(2026, 2, 28)),
        (date(2026, 3, 1), date(2026, 3, 31)),
        (date(2026, 4, 1), date(2026, 4, 10)),
    ]
    for start, end in chunks:
        assert (end.year, end.month) == (start.year, start.month)


def test_plan_candle_chunks_30m_is_quarterly() -> None:
    chunks = plan_candle_chunks("30m", date(2025, 11, 1), date(2026, 5, 1))
    assert chunks == [
        (date(2025, 11, 1), date(2025, 12, 31)),
        (date(2026, 1, 1), date(2026, 3, 31)),
        (date(2026, 4, 1), date(2026, 5, 1)),
    ]


def test_plan_candle_chunks_daily_is_decade() -> None:
    chunks = plan_candle_chunks("1d", date(2000, 1, 1), date(2026, 12, 31))
    assert chunks[0][0] == date(2000, 1, 1)
    assert chunks[-1][1] == date(2026, 12, 31)
    assert len(chunks) == 3
    for previous, current in pairwise(chunks):
        assert current[0] == previous[1] + timedelta(days=1)


def test_plan_candle_chunks_validation() -> None:
    with pytest.raises(ValueError, match="Unsupported"):
        plan_candle_chunks("2m", date(2026, 1, 1), date(2026, 1, 2))
    with pytest.raises(ValueError, match="on or before"):
        plan_candle_chunks("1d", date(2026, 1, 2), date(2026, 1, 1))
    with pytest.raises(ValueError, match="2022-01-01"):
        plan_candle_chunks("1m", date(2021, 12, 31), date(2022, 1, 5))


def test_parse_ltp_response_normalizes_decimals() -> None:
    payload = {
        "status": "success",
        "data": {
            "NSE_EQ:RELIANCE": {
                "last_price": Decimal("2900.50"),
                "instrument_token": "NSE_EQ|INE002A01018",
                "ltq": 10,
                "volume": 1200,
                "cp": Decimal("2890.00"),
            }
        },
    }
    ticks = parse_ltp_response(payload, UPSTOX_MAP, NOW)
    assert len(ticks) == 1
    tick = ticks[0]
    assert tick.instrument_id == "NSE:RELIANCE"
    assert tick.ltp == Decimal("2900.50")
    assert tick.prev_close == Decimal("2890.00")
    assert tick.cum_volume == 1200
    assert tick.exchange_ts == NOW
    assert tick.received_ts == NOW


def test_parse_ltp_response_rejects_unknown_token() -> None:
    payload = {
        "status": "success",
        "data": {
            "NSE_EQ:UNKNOWN": {
                "instrument_token": "NSE_EQ|NOPE",
                "last_price": 10,
            }
        },
    }
    with pytest.raises(Exception, match="Unmapped"):
        parse_ltp_response(payload, UPSTOX_MAP, NOW)


def test_parse_candle_response_sorts_ascending_utc() -> None:
    payload = {
        "status": "success",
        "data": {
            "candles": [
                [
                    "2026-12-22T09:16:00+05:30",
                    Decimal("101.0"),
                    Decimal("102.0"),
                    Decimal("100.5"),
                    Decimal("101.5"),
                    200,
                    0,
                ],
                [
                    "2026-12-22T09:15:00+05:30",
                    "100.0",
                    "101.0",
                    "99.5",
                    "101.0",
                    100,
                    0,
                ],
            ]
        },
    }
    candles = parse_candle_response(payload, "NSE:RELIANCE")
    assert [c.time for c in candles] == [
        datetime(2026, 12, 22, 3, 45, tzinfo=timezone.utc),
        datetime(2026, 12, 22, 3, 46, tzinfo=timezone.utc),
    ]
    assert candles[0].open == Decimal("100.0")
    assert candles[0].volume == 100
    assert isinstance(candles[0], Candle)


def test_parse_live_feed_frame_json_and_market_info() -> None:
    frame = {
        "type": "live_feed",
        "feeds": {
            "NSE_EQ|INE002A01018": {
                "firstLevelWithGreeks": {
                    "ltpc": {
                        "ltp": Decimal("2900.5"),
                        "ltt": "1797912000000",
                        "ltq": "75",
                        "cp": Decimal("2890.0"),
                    },
                    "vtt": "919725",
                }
            }
        },
        "currentTs": "1797912000050",
    }
    ticks = parse_live_feed_frame(json.dumps(frame, default=str), UPSTOX_MAP)
    assert len(ticks) == 1
    assert ticks[0].instrument_id == "NSE:RELIANCE"
    assert ticks[0].ltp == Decimal("2900.5")
    assert ticks[0].cum_volume == 919725
    assert ticks[0].exchange_ts == datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
    assert parse_live_feed_frame('{"type":"market_info"}', UPSTOX_MAP) == []


def test_parse_live_feed_frame_rejects_binary_protobuf() -> None:
    with pytest.raises(UpstoxFeedError, match="Protobuf"):
        parse_live_feed_frame(b"\xff\xfe\x00\x01", UPSTOX_MAP)


def test_upstox_provider_quotes_and_history_with_mock_transport() -> None:
    requested: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request)
        if request.url.path == "/v3/market-quote/ltp":
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "NSE_EQ:RELIANCE": {
                            "instrument_token": "NSE_EQ|INE002A01018",
                            "last_price": 2900.5,
                            "volume": 1200,
                            "cp": 2890.0,
                        }
                    },
                },
            )
        if request.url.path.startswith("/v3/historical-candle/"):
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "candles": [
                            [
                                "2026-12-22T09:15:00+05:30",
                                100.0,
                                101.0,
                                99.5,
                                101.0,
                                100,
                                0,
                            ]
                        ]
                    },
                },
            )
        return httpx.Response(404)

    async def scenario() -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = UpstoxProvider(
            access_token="opaque-token",  # noqa: S106
            instrument_map=UPSTOX_MAP,
            http_client=client,
            poll_interval=0.01,
            token_issued_at=NOW - timedelta(hours=1),
            now_fn=lambda: NOW,
        )
        try:
            quotes = await provider.get_ltp_quotes()
            assert quotes[0].instrument_id == "NSE:RELIANCE"
            assert quotes[0].ltp == Decimal("2900.5")
            assert provider.provider_instruments() == UPSTOX_MAP

            candles = await provider.get_candles(
                "NSE:RELIANCE",
                "1m",
                datetime(2026, 12, 22, 3, 45, tzinfo=timezone.utc),
                datetime(2026, 12, 22, 3, 46, tzinfo=timezone.utc),
            )
            assert len(candles) == 1
            assert candles[0].close == Decimal("101.0")
            assert len(requested) == 2
            assert requested[0].headers["Authorization"] == "Bearer opaque-token"
            assert "%7C" in str(requested[1].url)
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_upstox_provider_rejects_expired_token() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(500))

    async def scenario() -> None:
        client = httpx.AsyncClient(transport=transport)
        provider = UpstoxProvider(
            access_token="opaque-token",  # noqa: S106
            instrument_map=UPSTOX_MAP,
            http_client=client,
            token_issued_at=NOW - timedelta(days=1),
            now_fn=lambda: NOW,
        )
        try:
            with pytest.raises(UpstoxAuthError, match="AUTH_EXPIRED"):
                await provider.get_ltp_quotes()
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_upstox_provider_maps_http_errors() -> None:
    async def run_with_status(status: int) -> None:
        transport = httpx.MockTransport(
            lambda request: httpx.Response(status, json={"status": "error"})
        )
        client = httpx.AsyncClient(transport=transport)
        provider = UpstoxProvider(
            access_token="opaque-token",  # noqa: S106
            instrument_map=UPSTOX_MAP,
            http_client=client,
            token_issued_at=NOW - timedelta(hours=1),
            now_fn=lambda: NOW,
        )
        try:
            expected = UpstoxAuthError if status == 401 else UpstoxRateLimitError
            with pytest.raises(expected):
                await provider.get_ltp_quotes()
        finally:
            await client.aclose()

    asyncio.run(run_with_status(401))
    asyncio.run(run_with_status(429))


def test_angel_one_paise_and_timestamp_conversion() -> None:
    assert paise_to_rupees(22540) == Decimal("225.40")
    assert paise_to_rupees("290050") == Decimal("2900.50")
    assert ms_to_utc(1797912000123) == datetime(
        2026, 12, 22, 4, 0, 0, 123000, tzinfo=timezone.utc
    )
    with pytest.raises(AngelOneError):
        paise_to_rupees(True)


def test_angel_one_scrip_master_mapping() -> None:
    rows = [
        {
            "token": "2885",
            "symbol": "RELIANCE-EQ",
            "exch_seg": "NSE",
            "instrumenttype": "",
        },
        {
            "token": "11536",
            "symbol": "TCS-EQ",
            "exch_seg": "NSE",
            "instrumenttype": "",
        },
        {
            "token": "26000",
            "symbol": "NIFTY",
            "exch_seg": "NSE",
            "instrumenttype": "AMXIDX",
        },
        {
            "token": "500325",
            "symbol": "RELIANCE-EQ",
            "exch_seg": "BSE",
            "instrumenttype": "",
        },
    ]
    assert parse_scrip_master(rows) == {
        "2885": "NSE:RELIANCE",
        "11536": "NSE:TCS",
    }


def test_angel_one_normalize_tick_and_ws_message() -> None:
    mapping = {"2885": "NSE:RELIANCE"}
    raw = {
        "token": "2885",
        "exchange_timestamp": 1797912000123,
        "last_traded_price": 290050,
        "close_price": 289000,
        "volume_trade_for_the_day": 1200,
    }
    tick = normalize_tick(raw, mapping)
    assert tick.instrument_id == "NSE:RELIANCE"
    assert tick.ltp == Decimal("2900.50")
    assert tick.prev_close == Decimal("2890.00")
    assert tick.cum_volume == 1200
    assert tick.exchange_ts == datetime(
        2026, 12, 22, 4, 0, 0, 123000, tzinfo=timezone.utc
    )
    parsed = parse_ws_message(json.dumps(raw), mapping)
    assert [t.ltp for t in parsed] == [Decimal("2900.50")]
    with pytest.raises(AngelOneError):
        normalize_tick(raw, {})


def test_angel_one_history_windows_max_30_days() -> None:
    start = datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    end = datetime(2026, 3, 15, 15, 30, tzinfo=IST)
    windows = plan_history_windows(start, end)
    assert windows[0][0] == start
    assert windows[-1][1] == end
    for window_start, window_end in windows:
        assert window_end - window_start <= timedelta(days=30)
    for previous, current in pairwise(windows):
        assert current[0] == previous[1] + timedelta(seconds=1)
    with pytest.raises(ValueError):
        plan_history_windows(end, start)


def test_angel_one_scrip_cache_atomic_roundtrip(tmp_path: Path) -> None:
    cache = ScripMasterCache(tmp_path / "OpenAPIScripMaster.json")
    rows = [{"token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE"}]
    cache.save(rows)
    assert cache.load() == rows
    assert cache.load(max_age=timedelta(days=1), now=datetime.now(timezone.utc)) == rows
    assert (
        cache.load(
            max_age=timedelta(seconds=1),
            now=datetime.now(timezone.utc) + timedelta(days=2),
        )
        is None
    )
    assert not list(tmp_path.glob(".*.tmp"))


def test_mode_isolation_guard() -> None:
    with pytest.raises(ModeIsolationError, match="DATA_MODE"):
        Settings(DATA_MODE="paper").validate_mode_isolation()

    with pytest.raises(ModeIsolationError, match="only allows"):
        Settings(
            DATA_MODE="mock", MARKET_DATA_PROVIDER="upstox"
        ).validate_mode_isolation()

    with pytest.raises(ModeIsolationError, match="LIVE_DATABASE_URL"):
        Settings(
            DATA_MODE="live", MARKET_DATA_PROVIDER="upstox"
        ).validate_mode_isolation()

    common = {
        "DATA_MODE": "live",
        "MARKET_DATA_PROVIDER": "upstox",
        "LIVE_DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:5432/markets_live",
        "LIVE_REDIS_URL": "redis://:pw@127.0.0.1:6379/1",
    }
    live = Settings(**common)
    live.validate_mode_isolation()
    assert live.resolved_provider == "upstox"
    assert Settings().resolved_provider == "mock"

    with pytest.raises(ModeIsolationError, match="mock storage"):
        bad_db = Settings(
            **{
                **common,
                "LIVE_DATABASE_URL": (
                    "postgresql+asyncpg://u:p@127.0.0.1:5432/markets_mock"
                ),
            }
        )
        bad_db.validate_mode_isolation()

    with pytest.raises(ModeIsolationError, match="mock storage"):
        bad_redis = Settings(
            **{
                **common,
                "LIVE_REDIS_URL": "redis://:redispassword@127.0.0.1:6379/0",
            }
        )
        bad_redis.validate_mode_isolation()

    with pytest.raises(ModeIsolationError, match="MARKET_DATA_PROVIDER"):
        bad_provider = Settings(**{**common, "MARKET_DATA_PROVIDER": "fyers"})
        bad_provider.validate_mode_isolation()


def test_providers_implement_contracts() -> None:
    from app.providers.base import HistoricalDataProvider, MarketDataProvider

    assert issubclass(ReplayProvider, MarketDataProvider)
    assert isinstance(MockTickProvider(seed=1), MarketDataProvider)
    upstox = UpstoxProvider(
        access_token="opaque-token",  # noqa: S106
        instrument_map=UPSTOX_MAP,
    )
    angel = AngelOneProvider(
        api_key="key",
        client_code="client",
        mpin="mpin",
        totp_secret="totp",  # noqa: S106
        instrument_map={"2885": "NSE:RELIANCE"},
    )
    assert isinstance(upstox, MarketDataProvider)
    assert isinstance(upstox, HistoricalDataProvider)
    assert isinstance(angel, MarketDataProvider)
    assert isinstance(angel, HistoricalDataProvider)


def test_broker_credentials_stay_inside_providers() -> None:
    app_root = Path(__file__).resolve().parents[2] / "app"
    allowed = {
        app_root / "core" / "settings.py",
        app_root / "core" / "logging.py",
    }
    credential_markers = (
        "UPSTOX_ACCESS_TOKEN",
        "UPSTOX_CLIENT_SECRET",
        "ANGEL_API_KEY",
        "ANGEL_MPIN",
        "ANGEL_TOTP_SECRET",
        "Bearer ",
    )
    leaks: list[str] = []
    for path in app_root.rglob("*.py"):
        if "providers" in path.parts or path in allowed:
            continue
        text = path.read_text(encoding="utf-8")
        leaks.extend(
            f"{path.relative_to(app_root)}: {marker}"
            for marker in credential_markers
            if marker in text
        )
    assert leaks == []


def test_api_and_processor_do_not_touch_provider_tokens() -> None:
    app_root = Path(__file__).resolve().parents[2] / "app"
    for folder in ("api", "processor", "contracts"):
        for path in (app_root / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert "ProviderInstrument" not in text
            assert "provider_token" not in text


def test_provider_for_mode_mock_and_live() -> None:
    mock_provider = provider_for_mode(Settings())
    assert isinstance(mock_provider, MockTickProvider)

    live = Settings(
        DATA_MODE="live",
        MARKET_DATA_PROVIDER="upstox",
        LIVE_DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/markets_live",
        LIVE_REDIS_URL="redis://:pw@localhost:6379/1",
        UPSTOX_ACCESS_TOKEN="token",  # noqa: S106
    )
    upstox = provider_for_mode(live, {"upstox": UPSTOX_MAP})
    assert isinstance(upstox, UpstoxProvider)
    assert upstox.provider_instruments() == UPSTOX_MAP

    angel = provider_for_mode(
        Settings(
            DATA_MODE="live",
            MARKET_DATA_PROVIDER="angel_one",
            LIVE_DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/markets_live",
            LIVE_REDIS_URL="redis://:pw@localhost:6379/1",
        ),
        {"angel_one": {"2885": "NSE:RELIANCE"}},
    )
    assert isinstance(angel, AngelOneProvider)
    assert angel.provider_instruments() == {"2885": "NSE:RELIANCE"}


def test_provider_instruments_primary_key_is_source_and_instrument() -> None:
    pk_columns = [column.name for column in ProviderInstrument.__table__.primary_key]
    assert pk_columns == ["source", "instrument_id"]
