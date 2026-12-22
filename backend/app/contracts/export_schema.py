"""CLI script emitting combined JSON Schema for frontend codegen.

Run: python -m app.contracts.export_schema > frontend/src/contracts/schema.json
"""

import json
import sys
from pathlib import Path

from app.contracts.fundamentals import Fundamentals, ScreenerRow, StatementPeriod
from app.contracts.market import Candle, CorporateAction, Quote, Tick
from app.contracts.watchlist import Watchlist, WatchlistItem
from app.contracts.ws import WSEnvelope

SCHEMAS = {
    "Tick": Tick.model_json_schema(),
    "Quote": Quote.model_json_schema(),
    "Candle": Candle.model_json_schema(),
    "CorporateAction": CorporateAction.model_json_schema(),
    "StatementPeriod": StatementPeriod.model_json_schema(),
    "Fundamentals": Fundamentals.model_json_schema(),
    "ScreenerRow": ScreenerRow.model_json_schema(),
    "Watchlist": Watchlist.model_json_schema(),
    "WatchlistItem": WatchlistItem.model_json_schema(),
    "WSEnvelope": WSEnvelope.model_json_schema(),
}


def main() -> None:
    default_path = Path("frontend/src/contracts/schema.json")
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else default_path
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(SCHEMAS, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
