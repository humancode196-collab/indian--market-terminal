"""ML forecast integration tests: CLI, end-to-end forecast runs."""

from __future__ import annotations

import ast
import csv
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from scripts.ml_forecast import (
    ForecastRequest,
    JobQueue,
    OHLCVRecord,
    run_forecast,
)


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["date", "open", "high", "low", "close", "volume"]
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


class _TmpLoader:
    """Minimal loader reading CSVs from a directory."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def load(self, symbol: str, start_date: date, end_date: date) -> list[OHLCVRecord]:
        path = self.directory / f"{symbol.upper()}.csv"
        if not path.exists():
            return []
        rows: list[OHLCVRecord] = []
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
        rows.sort(key=lambda r: r.ts)
        return rows


def _make_loader(tmp_path: Path) -> _TmpLoader:
    return _TmpLoader(tmp_path)


def test_end_to_end_forecast_multiple_symbols(tmp_path: Path) -> None:
    """Two symbols produce independent forecasts from the same loader."""
    for symbol, base in (("RELIANCE", 2500), ("TCS", 3500)):
        rows = []
        for i in range(60):
            ts = date(2026, 10, 1) + timedelta(days=i)
            rows.append(
                {
                    "date": ts.isoformat(),
                    "open": str(base),
                    "high": str(base + 50),
                    "low": str(base - 50),
                    "close": str(base + i),
                    "volume": "1000000",
                }
            )
        _write_csv(tmp_path / f"{symbol}.csv", rows)

    loader = _make_loader(tmp_path)
    r_rel = run_forecast(
        ForecastRequest(symbol="RELIANCE", horizon_days=3), loader=loader
    )
    r_tcs = run_forecast(ForecastRequest(symbol="TCS", horizon_days=3), loader=loader)

    assert r_rel.symbol == "RELIANCE"
    assert r_tcs.symbol == "TCS"
    assert len(r_rel.points) == 3
    assert len(r_tcs.points) == 3
    assert r_rel.points[0].predicted_close != r_tcs.points[0].predicted_close


def test_end_to_end_idempotent(tmp_path: Path) -> None:
    """Same request produces identical results across runs."""
    rows = []
    for i in range(60):
        ts = date(2026, 10, 1) + timedelta(days=i)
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

    loader = _make_loader(tmp_path)
    req = ForecastRequest(symbol="RELIANCE", horizon_days=5)
    r1 = run_forecast(req, loader=loader)
    r2 = run_forecast(req, loader=loader)
    assert r1.points == r2.points


def test_forecaster_writes_no_core_imports() -> None:
    """ml_forecast module must not import from app.* or scripts.eod_sync."""
    ml_dir = Path(__file__).resolve().parents[2] / "scripts" / "ml_forecast"
    forbidden = ("app.", "scripts.eod_sync")
    for path in ml_dir.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                assert not any(
                    module == f or module.startswith(f + ".")
                    for f in forbidden
                ), f"{path.name}: imports forbidden module {module}"


def test_forecast_result_structure(tmp_path: Path) -> None:
    rows = []
    for i in range(60):
        ts = date(2026, 10, 1) + timedelta(days=i)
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

    loader = _make_loader(tmp_path)
    result = run_forecast(
        ForecastRequest(symbol="RELIANCE", horizon_days=5), loader=loader
    )

    assert isinstance(result.symbol, str)
    assert isinstance(result.model, str)
    assert isinstance(result.as_of, date)
    assert isinstance(result.horizon_days, int)
    assert isinstance(result.points, list)
    for point in result.points:
        assert isinstance(point.ts, date)
        assert isinstance(point.predicted_close, Decimal)
        assert point.confidence is None or isinstance(point.confidence, Decimal)


def test_job_queue_no_redis_integration() -> None:
    queue = JobQueue(url=None)
    assert queue.enqueue(ForecastRequest(symbol="RELIANCE")) is False
    assert queue.dequeue() is None
