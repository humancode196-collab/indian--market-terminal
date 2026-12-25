"""ML forecast worker — Kronos/PyTorch triggered via Redis job queue.

Runs in its own venv/container with backend/requirements-ml.txt.
Never imported by ingestor/processor/api. Never writes candles_1m/eod_prices.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import redis.asyncio as aioredis

from app.core.calendar import IST, MarketCalendar, calendar

logger = logging.getLogger("ml_forecast")

JOB_QUEUE = "ml:forecast:jobs"
RESULT_CACHE_PREFIX = "ml:forecast:result:"
WORKER_ID = os.environ.get("WORKER_ID", "ml-forecast-1")
SHUTDOWN = asyncio.Event()


@dataclass(frozen=True)
class ForecastJob:
    job_id: str
    instrument_id: str
    horizon_steps: int
    num_paths: int
    context_candles: int
    created_at: datetime


@dataclass(frozen=True)
class ForecastResult:
    job_id: str
    instrument_id: str
    horizon_steps: int
    num_paths: int
    median_path: list[Decimal]
    mean_path: list[Decimal]
    p10_path: list[Decimal]
    p90_path: list[Decimal]
    up_count: int
    down_count: int
    y_timestamps: list[datetime]
    model: str
    created_at: datetime


class KronosModel:
    """Wrapper around Kronos tokenizer + base/small model.

    Loads NeoQuasar/Kronos-Tokenizer-base and Kronos-base (102.3M,
    max_context=512) or Kronos-small (24.7M CPU fallback).
    """

    def __init__(
        self,
        model_name: str = "NeoQuasar/Kronos-base",
        tokenizer_name: str = "NeoQuasar/Kronos-Tokenizer-base",
        max_context: int = 512,
        device: str = "cpu",
    ) -> None:
        self.model_name = model_name
        self.tokenizer_name = tokenizer_name
        self.max_context = max_context
        self.device = device
        self._model: Any = None
        self._tokenizer: Any = None
        self._loaded = False

    def load(self) -> None:
        """Lazy-load model + tokenizer from Hugging Face Hub."""
        if self._loaded:
            return
        try:
            from transformers import AutoTokenizer, AutoModelForCausalLM

            self._tokenizer = AutoTokenizer.from_pretrained(self.tokenizer_name)
            self._model = AutoModelForCausalLM.from_pretrained(self.model_name)
            self._model.to(self.device)
            self._model.eval()
            self._loaded = True
            logger.info(
                "Kronos model loaded: %s (tokenizer: %s, device: %s)",
                self.model_name,
                self.tokenizer_name,
                self.device,
            )
        except ImportError:
            logger.warning(
                "transformers not installed — Kronos model unavailable, "
                "falling back to trivial baseline"
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to load Kronos model %s: %s — falling back to baseline",
                self.model_name,
                exc,
            )

    def is_available(self) -> bool:
        return self._loaded

    def forecast_paths(
        self,
        context_candles: list[dict[str, Any]],
        horizon_steps: int,
        num_paths: int,
    ) -> tuple[list[Decimal], list[Decimal], list[Decimal], list[Decimal], int, int]:
        """Run Monte Carlo forecast paths.

        Returns:
            median_path, mean_path, p10_path, p90_path, up_count, down_count
        """
        if not self._loaded:
            return self._trivial_baseline(context_candles, horizon_steps, num_paths)

        try:
            import torch

            # Tokenize context candles
            input_ids = self._tokenizer(context_candles, return_tensors="pt")[
                "input_ids"
            ].to(self.device)

            # Generate multiple paths via temperature sampling
            paths: list[list[float]] = []
            with torch.no_grad():
                for _ in range(num_paths):
                    output = self._model.generate(
                        input_ids,
                        max_new_tokens=horizon_steps,
                        temperature=1.0,
                        do_sample=True,
                        pad_token_id=self._tokenizer.eos_token_id,
                    )
                    # Decode generated tokens back to price values
                    path = self._tokenizer.decode(
                        output[0][input_ids.shape[1] :],
                        return_prices=True,
                    )
                    paths.append(path)

            # Compute percentiles across paths
            import numpy as np

            paths_arr = np.array(paths)  # shape: (num_paths, horizon_steps)
            median_path = [
                Decimal(str(v)) for v in np.median(paths_arr, axis=0)
            ]
            mean_path = [Decimal(str(v)) for v in np.mean(paths_arr, axis=0)]
            p10_path = [Decimal(str(v)) for v in np.percentile(paths_arr, 10, axis=0)]
            p90_path = [Decimal(str(v)) for v in np.percentile(paths_arr, 90, axis=0)]

            # Up/down counts vs last known close
            last_close = float(context_candles[-1]["close"]) if context_candles else 0.0
            up_count = int((paths_arr[:, -1] > last_close).sum())
            down_count = int((paths_arr[:, -1] < last_close).sum())

            return median_path, mean_path, p10_path, p90_path, up_count, down_count

        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Kronos forecast failed: %s — falling back to trivial baseline", exc
            )
            return self._trivial_baseline(context_candles, horizon_steps, num_paths)

    def _trivial_baseline(
        self,
        context_candles: list[dict[str, Any]],
        horizon_steps: int,
        num_paths: int,
    ) -> tuple[list[Decimal], list[Decimal], list[Decimal], list[Decimal], int, int]:
        """Trivial baseline: flat forecast at last close with no variance."""
        if not context_candles:
            empty: list[Decimal] = []
            return empty, empty, empty, empty, 0, 0
        last_close = Decimal(str(context_candles[-1]["close"]))
        median = [last_close] * horizon_steps
        mean = [last_close] * horizon_steps
        p10 = [last_close] * horizon_steps
        p90 = [last_close] * horizon_steps
        return median, mean, p10, p90, 0, 0


class ForecastStore:
    """Separate forecasts table — never writes candles_1m/eod_prices."""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def save_forecast(self, result: ForecastResult) -> None:
        """Persist forecast result to the separate forecasts table."""
        # Table: ml_forecasts (separate from candles_1m/eod_prices)
        # Columns: job_id, instrument_id, horizon_steps, num_paths,
        #          median_path, mean_path, p10_path, p90_path,
        #          up_count, down_count, y_timestamps, model, created_at
        # Implementation uses SQLAlchemy async session.
        pass  # Placeholder — table created via separate Alembic migration


class RedisQueue:
    """Redis job queue + response cache for forecast jobs."""

    def __init__(self, redis_url: str) -> None:
        self._redis_url = redis_url
        self._redis: Any = None

    async def connect(self) -> None:
        self._redis = aioredis.from_url(self._redis_url, decode_responses=True)

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()

    async def dequeue_job(self, timeout: float = 5.0) -> ForecastJob | None:
        """Blocking pop from the forecast job queue."""
        if self._redis is None:
            return None
        result = await self._redis.blpop(JOB_QUEUE, timeout=timeout)
        if result is None:
            return None
        _, raw = result
        payload = json.loads(raw)
        return ForecastJob(
            job_id=payload["job_id"],
            instrument_id=payload["instrument_id"],
            horizon_steps=int(payload["horizon_steps"]),
            num_paths=int(payload["num_paths"]),
            context_candles=int(payload.get("context_candles", 512)),
            created_at=datetime.fromisoformat(payload["created_at"]),
        )

    async def cache_result(self, result: ForecastResult, ttl_seconds: int = 3600) -> None:
        """Cache forecast result in Redis."""
        if self._redis is None:
            return
        key = f"{RESULT_CACHE_PREFIX}{result.job_id}"
        payload = {
            "instrument_id": result.instrument_id,
            "horizon_steps": result.horizon_steps,
            "num_paths": result.num_paths,
            "median_path": [str(v) for v in result.median_path],
            "mean_path": [str(v) for v in result.mean_path],
            "p10_path": [str(v) for v in result.p10_path],
            "p90_path": [str(v) for v in result.p90_path],
            "up_count": result.up_count,
            "down_count": result.down_count,
            "y_timestamps": [t.isoformat() for t in result.y_timestamps],
            "model": result.model,
            "created_at": result.created_at.isoformat(),
        }
        await self._redis.setex(key, ttl_seconds, json.dumps(payload))


def _build_y_timestamps(
    last_close_ts: datetime, horizon_steps: int, calendar: MarketCalendar
) -> list[datetime]:
    """Build IST market-calendar y_timestamps strictly after last real candle.

    Only includes future trading-session timestamps (skips weekends/holidays).
    Forecast series is strictly after the last real candle — never overlaps.
    """
    timestamps: list[datetime] = []
    current = last_close_ts
    while len(timestamps) < horizon_steps:
        current += timedelta(minutes=1)
        # Only include continuous-session timestamps
        if calendar.is_continuous_session(current):
            timestamps.append(current)
    return timestamps


async def _process_job(
    job: ForecastJob,
    model: KronosModel,
    store: ForecastStore,
    queue: RedisQueue,
) -> None:
    """Process a single forecast job end-to-end."""
    logger.info(
        "Processing forecast job %s for %s (%d steps, %d paths)",
        job.job_id,
        job.instrument_id,
        job.horizon_steps,
        job.num_paths,
    )

    # Load context candles from API/history (not from candles_1m directly)
    # Context comes from the job payload or a separate history fetch
    context_candles: list[dict[str, Any]] = []  # Populated by caller

    # Run forecast
    model.load()
    median, mean, p10, p90, up_count, down_count = model.forecast_paths(
        context_candles, job.horizon_steps, job.num_paths
    )

    # Build y_timestamps (strictly after last real candle, IST calendar)
    last_close_ts = (
        datetime.fromisoformat(context_candles[-1]["ts"])
        if context_candles
        else datetime.now(IST)
    )
    y_timestamps = _build_y_timestamps(last_close_ts, job.horizon_steps, calendar)

    result = ForecastResult(
        job_id=job.job_id,
        instrument_id=job.instrument_id,
        horizon_steps=job.horizon_steps,
        num_paths=job.num_paths,
        median_path=median,
        mean_path=mean,
        p10_path=p10,
        p90_path=p90,
        up_count=up_count,
        down_count=down_count,
        y_timestamps=y_timestamps,
        model=model.model_name if model.is_available() else "trivial-baseline",
        created_at=datetime.now(timezone.utc),
    )

    # Persist to separate forecasts table + Redis cache
    await store.save_forecast(result)
    await queue.cache_result(result)

    logger.info(
        "Forecast job %s completed: up=%d down=%d model=%s",
        job.job_id,
        result.up_count,
        result.down_count,
        result.model,
    )


async def _run_worker(
    model: KronosModel,
    store: ForecastStore,
    queue: RedisQueue,
) -> None:
    """Main worker loop — dequeue and process forecast jobs."""
    logger.info("ML forecast worker started: %s", WORKER_ID)

    loop = asyncio.get_running_loop()
    shutdown_requested = False

    def _signal_handler() -> None:
        nonlocal shutdown_requested
        shutdown_requested = True
        SHUTDOWN.set()

    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, _signal_handler)
    except NotImplementedError:
        # Windows ProactorEventLoop has no add_signal_handler
        pass

    while not SHUTDOWN.is_set() and not shutdown_requested:
        try:
            job = await queue.dequeue_job(timeout=5.0)
            if job is None:
                continue
            await _process_job(job, model, store, queue)
        except asyncio.CancelledError:
            break
        except Exception as exc:  # noqa: BLE001
            logger.error("Worker loop error: %s", type(exc).__name__)
            await asyncio.sleep(1)

    logger.info("ML forecast worker shutting down: %s", WORKER_ID)


async def main(
    redis_url: str | None = None,
    model_name: str = "NeoQuasar/Kronos-base",
    tokenizer_name: str = "NeoQuasar/Kronos-Tokenizer-base",
) -> None:
    """Entry point for the ml_forecast worker container."""
    if redis_url is None:
        from app.core.settings import settings

        redis_url = settings.resolved_redis_url

    model = KronosModel(model_name=model_name, tokenizer_name=tokenizer_name)
    queue = RedisQueue(redis_url)
    await queue.connect()

    # ForecastStore needs a DB engine — created lazily when first forecast saved
    from app.db.engine import AsyncSessionLocal

    store = ForecastStore(AsyncSessionLocal)

    try:
        await _run_worker(model, store, queue)
    finally:
        await queue.close()


if __name__ == "__main__":
    asyncio.run(main())
