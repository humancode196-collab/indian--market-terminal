"""Angel One SmartAPI adapter (optional secondary live provider)."""

from app.providers.angel_one.adapter import (
    INTERVAL_MAP,
    AngelOneAuthError,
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

__all__ = [
    "INTERVAL_MAP",
    "AngelOneAuthError",
    "AngelOneError",
    "AngelOneProvider",
    "ScripMasterCache",
    "ms_to_utc",
    "normalize_tick",
    "paise_to_rupees",
    "parse_scrip_master",
    "parse_ws_message",
    "plan_history_windows",
]
