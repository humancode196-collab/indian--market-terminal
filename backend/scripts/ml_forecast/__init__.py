"""ML forecast worker — isolated from ingestor / processor / api.

Runs in a separate venv/container with ``backend/requirements-ml.txt``.
Never imports ``app.ingestor``, ``app.processor``, ``app.api`` or
``scripts.eod_sync``. Produces price forecasts for NSE instruments using
the Kronos (PyTorch) model when available, with graceful degradation.

Public API:
    ForecastRequest, ForecastResult, OHLCVRecord
    HistoricalDataLoader (protocol)
    run_forecast(request, *, loader=None, queue=None, now=None)
    forecast_cli(argv)
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

SOURCE_NAME = "ml_forecast"
IST = ZoneInfo("Asia/Kolkata")

DEFAULT_MODEL = "kronos"
DEFAULT_HORIZON_DAYS = 5
MAX_HORIZON_DAYS = 30
MIN_HISTORY_DAYS = 60


class MLForecastError(RuntimeError):
    """Raised for unsafe or malformed ML forecast inputs."""


@dataclass(frozen=True)
class OHLCVRecord:
    symbol: str
    ts: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int


@dataclass(frozen=True)
class ForecastPoint:
    ts: date
    predicted_close: Decimal
    confidence: Decimal | None


@dataclass(frozen=True)
class ForecastRequest:
    symbol: str
    horizon_days: int = DEFAULT_HORIZON_DAYS
    model: str = DEFAULT_MODEL
    as_of: date | None = None

    def __post_init__(self) -> None:
        if not self.symbol or not self.symbol.strip():
            raise MLForecastError("symbol is required")
        if self.horizon_days < 1 or self.horizon_days > MAX_HORIZON_DAYS:
            raise MLForecastError(
                f"horizon_days must be between 1 and {MAX_HORIZON_DAYS}, "
                f"got {self.horizon_days}"
            )
        object.__setattr__(self, "symbol", self.symbol.strip().upper())


@dataclass(frozen=True)
class ForecastResult:
    symbol: str
    model: str
    as_of: date
    horizon_days: int
    points: list[ForecastPoint]
    source: str = SOURCE_NAME
    warnings: list[str] = field(default_factory=list)


class HistoricalDataLoader(Protocol):
    """Load historical OHLCV bars for a symbol."""

    def load(
        self, symbol: str, start_date: date, end_date: date
    ) -> list[OHLCVRecord]: ...


class _FileHistoricalDataLoader:
    """Read OHLCV from CSV files in a directory (one file per symbol).

    Each CSV must have columns: date,open,high,low,close,volume
    """

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def load(
        self, symbol: str, start_date: date, end_date: date
    ) -> list[OHLCVRecord]:
        import csv

        path = self.directory / f"{symbol.upper()}.csv"
        if not path.exists():
            return []
        rows: list[OHLCVRecord] = []
        try:
            with path.open("r", encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    try:
                        ts = date.fromisoformat((row.get("date") or "").strip())
                    except ValueError:
                        continue
                    if ts < start_date or ts > end_date:
                        continue
                    rows.append(
                        OHLCVRecord(
                            symbol=symbol.upper(),
                            ts=ts,
                            open=Decimal((row.get("open") or "0").strip()),
                            high=Decimal((row.get("high") or "0").strip()),
                            low=Decimal((row.get("low") or "0").strip()),
                            close=Decimal((row.get("close") or "0").strip()),
                            volume=int((row.get("volume") or "0").strip()),
                        )
                    )
        except (OSError, ValueError) as exc:
            logger.warning("failed to load history for %s: %s", symbol, exc)
            return []
        rows.sort(key=lambda r: r.ts)
        return rows


# ---------------------------------------------------------------------------
# Model loading (Kronos / PyTorch) — graceful degradation
# ---------------------------------------------------------------------------


class _ModelStub:
    """Fallback model used when torch/Kronos is unavailable.

    Produces a naive persistence forecast (last close repeated) so the
    worker always returns a deterministic result without ML deps.
    """

    def forecast(
        self, history: list[OHLCVRecord], horizon_days: int
    ) -> list[ForecastPoint]:
        if not history:
            return []
        last = history[-1]
        base = last.close
        points: list[ForecastPoint] = []
        current = last.ts
        for _ in range(horizon_days):
            current += timedelta(days=1)
            points.append(
                ForecastPoint(
                    ts=current,
                    predicted_close=base,
                    confidence=Decimal("0.5"),
                )
            )
        return points


def _try_import_torch() -> Any | None:
    """Import torch if available, return None otherwise."""
    try:
        import torch  # type: ignore[import-not-found]

        return torch
    except ImportError:
        return None


def load_model(model_name: str = DEFAULT_MODEL) -> Any:
    """Load the forecast model.

    Returns a model object with a ``forecast(history, horizon_days)``
    method. Falls back to a deterministic stub when torch/Kronos is not
    available so the worker remains runnable in test/CI environments.
    """
    torch = _try_import_torch()
    if torch is None:
        logger.warning(
            "torch is not installed; using deterministic stub model for %s",
            model_name,
        )
        return _ModelStub()
    try:
        # Kronos is installed from Hugging Face hub; import lazily.
        from kronos import KronosForPrediction  # type: ignore[import-not-found]

        model = KronosForPrediction.from_pretrained(
            f"neoquasar/kronos-{model_name}"
        )
        model.eval()
        return model
    except Exception as exc:  # model load must degrade
        logger.warning(
            "could not load Kronos model %s: %s; using stub", model_name, exc
        )
        return _ModelStub()


# ---------------------------------------------------------------------------
# Forecast engine
# ---------------------------------------------------------------------------


def _history_checksum(records: Iterable[OHLCVRecord]) -> str:
    digest = hashlib.sha256()
    for record in sorted(records, key=lambda r: (r.symbol, r.ts)):
        payload = json.dumps(
            {
                "symbol": record.symbol,
                "ts": record.ts.isoformat(),
                "open": str(record.open),
                "high": str(record.high),
                "low": str(record.low),
                "close": str(record.close),
                "volume": record.volume,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def _forecast_checksum(
    request: ForecastRequest, history_digest: str
) -> str:
    payload = json.dumps(
        {
            "symbol": request.symbol,
            "horizon_days": request.horizon_days,
            "model": request.model,
            "as_of": (request.as_of or date.min).isoformat(),
            "history_digest": history_digest,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def run_forecast(
    request: ForecastRequest,
    *,
    loader: HistoricalDataLoader | None = None,
    now: datetime | None = None,
) -> ForecastResult:
    """Produce a forecast for ``request``.

    Loads history via ``loader`` (default: file-based loader under
    ``<project>/data/ml_forecast``), runs the model, and returns a
    ``ForecastResult``. Never touches the live tick path.
    """
    local_now = _normalize_now(now)
    if request.as_of is None:
        as_of = local_now.date()
    else:
        as_of = request.as_of

    if request.horizon_days < 1 or request.horizon_days > MAX_HORIZON_DAYS:
        raise MLForecastError(
            f"horizon_days must be between 1 and {MAX_HORIZON_DAYS}, "
            f"got {request.horizon_days}"
        )

    if not request.symbol or not request.symbol.strip():
        raise MLForecastError("symbol is required")

    symbol = request.symbol.strip().upper()

    history_start = as_of - timedelta(days=365)
    if loader is None:
        data_dir = Path(__file__).resolve().parents[3] / "data" / "ml_forecast"
        loader = _FileHistoricalDataLoader(data_dir)

    history = loader.load(symbol, history_start, as_of)
    if len(history) < MIN_HISTORY_DAYS:
        return ForecastResult(
            symbol=symbol,
            model=request.model,
            as_of=as_of,
            horizon_days=request.horizon_days,
            points=[],
            warnings=[
                f"insufficient history for {symbol}: "
                f"{len(history)} bars < {MIN_HISTORY_DAYS} required"
            ],
        )

    model = load_model(request.model)
    try:
        points = model.forecast(history, request.horizon_days)
    except Exception as exc:  # inference must degrade
        logger.warning("inference failed for %s: %s", symbol, exc)
        points = []

    return ForecastResult(
        symbol=symbol,
        model=request.model,
        as_of=as_of,
        horizon_days=request.horizon_days,
        points=points,
    )


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(IST)
    if now.tzinfo is None:
        return now.replace(tzinfo=IST)
    return now.astimezone(IST)


# ---------------------------------------------------------------------------
# Redis job queue (optional, only when redis is installed)
# ---------------------------------------------------------------------------


class JobQueue:
    """Redis-backed job queue for forecast requests.

    Pushes ``ForecastRequest`` JSON to a Redis list and pops results from
    another. Safe to instantiate without a running Redis server; enqueue/
    dequeue degrade to no-ops when redis is unavailable.
    """

    def __init__(self, url: str | None = None, queue_name: str = "ml_forecast") -> None:
        self.url = url
        self.queue_name = queue_name
        self._client: Any = None
        self._connect_attempted: bool = False

    def _connect(self) -> Any:
        # Cache the result so repeated calls don't retry a dead connection.
        if self._connect_attempted:
            return self._client
        self._connect_attempted = True
        if self.url is None:
            self._client = None
            return None
        try:
            import redis  # type: ignore[import-not-found]

            client = redis.Redis.from_url(self.url, decode_responses=True)
            client.ping()
            self._client = client
            return client
        except ImportError:
            logger.warning("redis not installed; job queue disabled")
            self._client = None
            return None
        except Exception as exc:  # redis connection must degrade
            logger.warning("redis unavailable: %s; job queue disabled", exc)
            self._client = None
            return None

    def enqueue(self, request: ForecastRequest) -> bool:
        client = self._connect()
        if client is None:
            return False
        payload = json.dumps(asdict(request), default=str)
        client.rpush(self.queue_name, payload)
        return True

    def dequeue(self) -> ForecastRequest | None:
        client = self._connect()
        if client is None:
            return None
        raw = client.lpop(self.queue_name)
        if raw is None:
            return None
        data = json.loads(raw)
        return ForecastRequest(
            symbol=str(data["symbol"]),
            horizon_days=int(data.get("horizon_days", DEFAULT_HORIZON_DAYS)),
            model=str(data.get("model", DEFAULT_MODEL)),
            as_of=date.fromisoformat(data["as_of"]) if data.get("as_of") else None,
        )


__all__ = [
    "DEFAULT_HORIZON_DAYS",
    "DEFAULT_MODEL",
    "SOURCE_NAME",
    "ForecastPoint",
    "ForecastRequest",
    "ForecastResult",
    "HistoricalDataLoader",
    "JobQueue",
    "MLForecastError",
    "OHLCVRecord",
    "load_model",
    "run_forecast",
]
