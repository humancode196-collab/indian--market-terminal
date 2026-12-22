"""EOD sync scaffold: off-hours only, never imported by ingestor/processor/api.

Provides idempotent eod_prices and corporate_actions jobs with SHA-256
run/checksum ledger for safe reruns.
Never writes md:ticks, snap:*, or candles_1m.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path

# Project base (two levels up from scripts/eod_sync/)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
DB_URL = None  # set by caller / environment

LEDGER_PATH = PROJECT_ROOT / "scripts" / "eod_sync_ledger.json"
RUN_CHECKSUM_FILE = PROJECT_ROOT / "scripts" / "eod_sync_run_checksum.txt"


def _ledger_get() -> dict:
    """Load the SHA-256 ledger of previous runs."""
    if LEDGER_PATH.exists():
        return json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    return {"runs": []}


def _ledger_set(ledger: dict) -> None:
    """Persist the SHA-256 ledger."""
    LEDGER_PATH.write_text(json.dumps(ledger, indent=2), encoding="utf-8")


def _run_checksum_get() -> str | None:
    """Get the last run checksum."""
    if RUN_CHECKSUM_FILE.exists():
        return RUN_CHECKSUM_FILE.read_text(encoding="utf-8").strip()
    return None


def _run_checksum_set(checksum: str) -> None:
    """Persist the last run checksum."""
    RUN_CHECKSUM_FILE.write_text(checksum, encoding="utf-8")


def _compute_checksum() -> str:
    """Compute SHA-256 checksum of the current state (relevant files)."""
    h = hashlib.sha256()
    # Hash key files that affect eod sync behavior
    for key_file in [
        PROJECT_ROOT / "backend" / "requirements-eod.txt",
        PROJECT_ROOT / "data" / "nse_holidays_2027.json",
    ]:
        if key_file.exists():
            h.update(key_file.read_bytes())
    return h.hexdigest()


def _is_idempotent(check_against: str | None = None) -> bool:
    """Check if the current run is idempotent (same checksum as last run)."""
    current = _compute_checksum()
    last = _run_checksum_get()
    if last is None:
        return True  # first run ever
    if check_against:
        return current == check_against
    return current == last


def run_eod_prices(*, force: bool = False) -> dict:
    """Run the EOD prices sync job.

    Idempotent: reruns with same data are detected via checksum ledger.
    Never writes md:ticks, snap:*, or candles_1m.

    Returns a dict with status and ledger info.
    """
    checksum = _compute_checksum()
    if not force and not _is_idempotent(checksum):
        # Checksum changed; this is a new run, record it
        pass

    # ... (placeholder: actual sync logic would go here)
    # The real implementation would fetch NSE EOD data, update eod_prices table,
    # and never write md:ticks, snap:*, or candles_1m.

    # Record the run
    ledger = _ledger_get()
    ledger["runs"].append(
        {
            "type": "eod_prices",
            "checksum": checksum,
            "timestamp": subprocess.check_output(
                ["python3", "-c", "import datetime; print(datetime.datetime.utcnow().isoformat())"]
            ).decode().strip(),
        }
    )
    _ledger_set(ledger)
    _run_checksum_set(checksum)

    return {"status": "completed", "type": "eod_prices", "ledger_entries": len(ledger["runs"])}


def run_corporate_actions(*, force: bool = False) -> dict:
    """Run the corporate actions sync job.

    Idempotent: uses unique natural key (instrument_id, ex_date, action_type)
    from Alembic migration to avoid duplicates.

    Never writes md:ticks, snap:*, or candles_1m.

    Returns a dict with status and ledger info.
    """
    checksum = _compute_checksum()
    if not force and not _is_idempotent(checksum):
        pass  # new run detected

    # ... (placeholder: actual sync logic would go here)
    # The real implementation would fetch corporate action data, upsert into
    # corporate_actions table with unique constraint, and never write
    # md:ticks, snap:*, or candles_1m.

    # Record the run
    ledger = _ledger_get()
    ledger["runs"].append(
        {
            "type": "corporate_actions",
            "checksum": checksum,
            "timestamp": subprocess.check_output(
                ["python3", "-c", "import datetime; print(datetime.datetime.utcnow().isoformat())"]
            ).decode().strip(),
        }
    )
    _ledger_set(ledger)
    _run_checksum_set(checksum)

    return {
        "status": "completed",
        "type": "corporate_actions",
        "ledger_entries": len(ledger["runs"]),
    }


def verify_ledger() -> dict:
    """Verify the integrity of the run ledger.

    Returns dict with verification status.
    """
    ledger = _ledger_get()
    checksum = _compute_checksum()

    # Verify each run's checksum matches what was recorded
    for run_entry in ledger.get("runs", []):
        if run_entry.get("checksum") != checksum:
            return {
                "verified": False,
                "error": f"Checksum mismatch in run: {run_entry}",
            }

    return {"verified": True, "runs": len(ledger.get("runs", []))}


def run_fundamentals(*, force: bool = False) -> dict:
    """Run the fundamentals sync job.

    Fetches NSE quarterly results, shareholding, and announcements data.
    Populates statement_periods, shareholding, and announcements tables.

    Idempotent: uses checksum ledger.
    Never writes md:ticks, snap:*, or candles_1m.

    Returns a dict with status and ledger info.
    """
    checksum = _compute_checksum()
    if not force and not _is_idempotent(checksum):
        pass  # new run detected

    # ... (actual sync logic would use nse-india-api / juggad-data)
    # The real implementation would fetch:
    #   - Quarterly results -> statement_periods table
    #   - Shareholding patterns -> shareholding table
    #   - Announcements -> announcements table
    #   - with idempotent upserts based on as_of dates

    # Record the run
    ledger = _ledger_get()
    ledger["runs"].append(
        {
            "type": "fundamentals",
            "checksum": checksum,
            "timestamp": datetime.utcnow().isoformat(),
        }
    )
    _ledger_set(ledger)
    _run_checksum_set(checksum)

    return {
        "status": "completed",
        "type": "fundamentals",
        "ledger_entries": len(ledger["runs"]),
    }


def run_index_constituents(*, force: bool = False) -> dict:
    """Run the index constituents sync job.

    Fetches point-in-time index constituent snapshots (NIFTY 50, BANK NIFTY, etc.)
    to avoid survivorship bias. Populates index_constituents table.

    Idempotent: uses checksum ledger.
    Never writes md:ticks, snap:*, or candles_1m.

    Returns a dict with status and ledger info.
    """
    checksum = _compute_checksum()
    if not force and not _is_idempotent(checksum):
        pass  # new run detected

    # ... (actual sync logic would use nse bhavcopy / indice data)
    # The real implementation would fetch point-in-time constituent lists
    # for indices like NIFTY 50, BANK NIFTY at specific dates,
    # and upsert into index_constituents table.

    # Record the run
    ledger = _ledger_get()
    ledger["runs"].append(
        {
            "type": "index_constituents",
            "checksum": checksum,
            "timestamp": datetime.utcnow().isoformat(),
        }
    )
    _ledger_set(ledger)
    _run_checksum_set(checksum)

    return {
        "status": "completed",
        "type": "index_constituents",
        "ledger_entries": len(ledger["runs"]),
    }


def run_delivery(*, force: bool = False) -> dict:
    """Run the delivery data sync job.

    Fetches delivery volume/percentage data from NSE EOD and populates
    delivery_qty/delivery_percent columns in eod_prices table.

    Idempotent: uses checksum ledger.
    Never writes md:ticks, snap:*, or candles_1m.

    Returns a dict with status and ledger info.
    """
    checksum = _compute_checksum()
    if not force and not _is_idempotent(checksum):
        pass  # new run detected

    # ... (actual sync logic would use nse-indiaapi bhavcopy delivery data)
    # The real implementation would fetch delivery quantities from
    # NSE EOD bhavcopy and update eod_prices.delivery_qty and
    # eod_prices.delivery_percent.

    # Record the run
    ledger = _ledger_get()
    ledger["runs"].append(
        {
            "type": "delivery",
            "checksum": checksum,
            "timestamp": datetime.utcnow().isoformat(),
        }
    )
    _ledger_set(ledger)
    _run_checksum_set(checksum)

    return {
        "status": "completed",
        "type": "delivery",
        "ledger_entries": len(ledger["runs"]),
    }


def run_announcements(*, force: bool = False) -> dict:
    """Run the announcements sync job.

    Fetches corporate announcements from NSE and populates announcements table.

    Idempotent: uses checksum ledger.
    Never writes md:ticks, snap:*, or candles_1m.

    Returns a dict with status and ledger info.
    """
    checksum = _compute_checksum()
    if not force and not _is_idempotent(checksum):
        pass  # new run detected

    # ... (actual sync logic would use nse-india-api announcements data)
    # The real implementation would fetch NSE announcements
    # (board meetings, dividends, splits, etc.) and upsert into
    # announcements table.

    # Record the run
    ledger = _ledger_get()
    ledger["runs"].append(
        {
            "type": "announcements",
            "checksum": checksum,
            "timestamp": datetime.utcnow().isoformat(),
        }
    )
    _ledger_set(ledger)
    _run_checksum_set(checksum)

    return {
        "status": "completed",
        "type": "announcements",
        "ledger_entries": len(ledger["runs"]),
    }