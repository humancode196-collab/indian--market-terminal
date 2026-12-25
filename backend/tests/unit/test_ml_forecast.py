"""ML forecast unit tests: data loading, checksums, forecast engine."""

from __future__ import annotations

import csv
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from scripts.ml_forecast import (
    DEFAULT_HORIZON_DAYS,
    DEFAULT_MODEL,
    ForecastRequest,
    ForecastResult,
    JobQueue,
    MLForecastError,
    OHLCVRecord,
    _FileHistoricalDataLoader,
    _forecast_checksum,
    _history_checksum,
    load_model,
    run_forecast,
)

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "ml_forecast"


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["date", "open", "high", "low", "close", "volume"]
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def test_ohlcv_record_creation() -> None:
    record = OHLCVRecord(
        symbol="RELIANCE",
        ts=date(2026, 12, 24),
        open=Decimal("2500.00"),
        high=Decimal("2550.00"),
        low=Decimal("2490.00"),
        close=Decimal("2540.00"),
        volume=1000000,
    )
    assert record.symbol == "RELIANCE"
    assert record.close == Decimal("2540.00")


def test_forecast_request_defaults() -> None:
    req = ForecastRequest(symbol="RELIANCE")
    assert req.symbol == "RELIANCE"
    assert req.horizon_days == DEFAULT_HORIZON_DAYS
    assert req.model == DEFAULT_MODEL
    assert req.as_of is None


def test_forecast_request_validation_bad_horizon() -> None:
    with pytest.raises(MLForecastError):
        ForecastRequest(symbol="RELIANCE", horizon_days=0)
    with pytest.raises(MLForecastError):
        ForecastRequest(symbol="RELIANCE", horizon_days=31)


def test_forecast_request_validation_empty_symbol() -> None:
    with pytest.raises(MLForecastError):
        ForecastRequest(symbol="")


def test_file_loader_missing_file(tmp_path: Path) -> None:
    loader = _FileHistoricalDataLoader(tmp_path)
    rows = loader.load("RELIANCE", date(2026, 12, 1), date(2026, 12, 24))
    assert rows == []


def test_file_loader_reads_csv(tmp_path: Path) -> None:
    _write_csv(
        tmp_path / "RELIANCE.csv",
        [
            {
                "date": "2026-12-20",
                "open": "2500.00",
                "high": "2550.00",
                "low": "2490.00",
                "close": "2540.00",
                "volume": "1000000",
            },
            {
                "date": "2026-12-21",
                "open": "2540.00",
                "high": "2560.00",
                "low": "2530.00",
                "close": "2550.00",
                "volume": "1100000",
            },
        ],
    )
    loader = _FileHistoricalDataLoader(tmp_path)
    rows = loader.load("RELIANCE", date(2026, 12, 20), date(2026, 12, 21))
    assert len(rows) == 2
    assert rows[0].symbol == "RELIANCE"
    assert rows[0].close == Decimal("2540.00")
    assert rows[1].close == Decimal("2550.00")
    assert rows[1].volume == 1100000


def test_file_loader_date_filter(tmp_path: Path) -> None:
    _write_csv(
        tmp_path / "RELIANCE.csv",
        [
            {
                "date": "2026-12-20",
                "open": "2500.00",
                "high": "2550.00",
                "low": "2490.00",
                "close": "2540.00",
                "volume": "1000000",
            },
            {
                "date": "2026-12-23",
                "open": "2550.00",
                "high": "2570.00",
                "low": "2540.00",
                "close": "2560.00",
                "volume": "1200000",
            },
            {
                "date": "2026-12-24",
                "open": "2560.00",
                "high": "2580.00",
                "low": "2550.00",
                "close": "2570.00",
                "volume": "1300000",
            },
        ],
    )
    loader = _FileHistoricalDataLoader(tmp_path)
    rows = loader.load("RELIANCE", date(2026, 12, 21), date(2026, 12, 23))
    assert len(rows) == 1
    assert rows[0].ts == date(2026, 12, 23)


def test_history_checksum_deterministic() -> None:
    records = [
        OHLCVRecord(
            "RELIANCE", date(2026, 12, 24),
            Decimal("1"), Decimal("2"), Decimal("0"), Decimal("1"), 100,
        ),
        OHLCVRecord(
            "RELIANCE", date(2026, 12, 23),
            Decimal("1"), Decimal("2"), Decimal("0"), Decimal("1"), 100,
        ),
    ]
    h1 = _history_checksum(records)
    h2 = _history_checksum(reversed(list(records)))
    assert h1 == h2
    assert len(h1) == 64


def test_forecast_checksum_deterministic() -> None:
    req = ForecastRequest(symbol="RELIANCE", horizon_days=5, model=DEFAULT_MODEL)
    h1 = _forecast_checksum(req, "abc")
    h2 = _forecast_checksum(req, "abc")
    assert h1 == h2
    assert len(h1) == 64


def test_forecast_checksum_changes_with_input() -> None:
    req_a = ForecastRequest(symbol="RELIANCE", horizon_days=5)
    req_b = ForecastRequest(symbol="TCS", horizon_days=5)
    assert _forecast_checksum(req_a, "digest") != _forecast_checksum(req_b, "digest")


def test_run_forecast_insufficient_history(tmp_path: Path) -> None:
    loader = _FileHistoricalDataLoader(tmp_path)
    result = run_forecast(
        ForecastRequest(symbol="RELIANCE", horizon_days=5),
        loader=loader,
    )
    assert isinstance(result, ForecastResult)
    assert result.symbol == "RELIANCE"
    assert result.points == []
    assert len(result.warnings) == 1
    assert "insufficient history" in result.warnings[0].lower()


def test_run_forecast_stub_model(tmp_path: Path) -> None:
    # 60 days of history
    start = date(2026, 10, 1)
    rows = []
    for i in range(60):
        ts = start + timedelta(days=i)
        rows.append(
            {
                "date": ts.isoformat(),
                "open": "2500.00",
                "high": "2550.00",
                "low": "2490.00",
                "close": f"{2500 + i}.00",
                "volume": "1000000",
            }
        )
    _write_csv(tmp_path / "RELIANCE.csv", rows)
    loader = _FileHistoricalDataLoader(tmp_path)

    as_of = date(2026, 12, 24)
    result = run_forecast(
        ForecastRequest(symbol="RELIANCE", horizon_days=5, as_of=as_of),
        loader=loader,
    )
    assert result.symbol == "RELIANCE"
    assert result.as_of == as_of
    assert result.horizon_days == 5
    assert len(result.points) == 5
    # Stub model repeats last close
    last_close = Decimal("2559.00")
    for point in result.points:
        assert point.predicted_close == last_close
        assert point.confidence == Decimal("0.5")


def test_run_forecast_horizon_one(tmp_path: Path) -> None:
    start = date(2026, 10, 1)
    rows = []
    for i in range(60):
        ts = start + timedelta(days=i)
        rows.append(
            {
                "date": ts.isoformat(),
                "open": "2500.00",
                "high": "2550.00",
                "low": "2490.00",
                "close": f"{2500 + i}.00",
                "volume": "1000000",
            }
        )
    _write_csv(tmp_path / "RELIANCE.csv", rows)
    loader = _FileHistoricalDataLoader(tmp_path)
    result = run_forecast(
        ForecastRequest(symbol="RELIANCE", horizon_days=1),
        loader=loader,
    )
    assert len(result.points) == 1


def test_load_model_returns_stub_without_kronos(monkeypatch: Any) -> None:
    import scripts.ml_forecast as ml

    # Force torch import to fail
    monkeypatch.setattr(ml, "_try_import_torch", lambda: None)
    model = load_model(DEFAULT_MODEL)
    # Stub model has a forecast method
    history = [
        OHLCVRecord(
            "RELIANCE", date(2026, 12, 24),
            Decimal("1"), Decimal("2"), Decimal("0"), Decimal("1"), 100,
        )
    ]
    points = model.forecast(history, 3)
    assert len(points) == 3


def test_job_queue_without_redis() -> None:
    queue = JobQueue(url=None)
    assert queue.enqueue(ForecastRequest(symbol="RELIANCE")) is False
    assert queue.dequeue() is None


def test_job_queue_with_bad_redis_url() -> None:
    queue = JobQueue(url="redis://nonexistent:6379/0")
    assert queue.enqueue(ForecastRequest(symbol="RELIANCE")) is False
    assert queue.dequeue() is None


def test_result_json_serializable(tmp_path: Path) -> None:
    start = date(2026, 10, 1)
    rows = []
    for i in range(60):
        ts = start + timedelta(days=i)
        rows.append(
            {
                "date": ts.isoformat(),
                "open": "2500.00",
                "high": "2550.00",
                "low": "2490.00",
                "close": f"{2500 + i}.00",
                "volume": "1000000",
            }
        )
    _write_csv(tmp_path / "RELIANCE.csv", rows)
    loader = _FileHistoricalDataLoader(tmp_path)
    result = run_forecast(
        ForecastRequest(symbol="RELIANCE", horizon_days=3),
        loader=loader,
    )
    # Should be JSON-serializable
    payload = json.dumps(
        {
            "symbol": result.symbol,
            "model": result.model,
            "as_of": result.as_of.isoformat(),
            "horizon_days": result.horizon_days,
            "points": [
                {"ts": p.ts.isoformat(), "close": str(p.predicted_close)}
                for p in result.points
            ],
        }
    )
    assert "RELIANCE" in payload
