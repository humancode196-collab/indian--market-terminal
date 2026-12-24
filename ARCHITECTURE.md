# Architecture — Indian Markets Terminal

This document locks the runtime topology, module boundaries, data-source policy,
and calendar rules. `PROJECT_BLUEPRINT.md` remains the product specification;
`PLAN.md` maps this architecture to milestones.

## 1. Locked Three-Process Data Path

```text
MarketDataProvider (mock | upstox | angel_one)
        │  Tick (Decimal prices, UTC timestamps)
        ▼
Process 1: ingestor ── XADD md:ticks (AOF, MAXLEN ~ 2,000,000)
        ▼
Process 2: processor (single writer)
        ├── lua_snapshot.lua: atomic HSET snap:{id} + PUBLISH md:live:{id}
        ├── 1m candle builder (cum_volume deltas, IST continuous session only)
        └── COMMIT to TimescaleDB candles_1m -> XACK
        ▼
Redis snap:*/md:live:*  +  TimescaleDB candles_1m -> caggs 5m/15m/1d
        ▼
Process 3: api (FastAPI, READ-ONLY for market data; watchlists are the only writes)
        ├── REST /api/v1/*
        └── WS /ws/market-data (150 ms coalescer, 200 subs/socket, slow-client drop)
        ▼
React + Zustand (single WS, Zod-validated frames, ref-counted subs)
Dockview workspace + Lightweight Charts v5
```

Hard invariants:

- `ingestor` never writes TimescaleDB. `processor` is the only writer to
  `candles_1m`, `snap:*`, and `md:live:*`. `api` never writes market data.
- `api` is the only process that serves the frontend.
- Off-hours EOD sync, backtests, ML forecast jobs, and scanners **never** run on
  the live tick path (see Sections 5 and 7).
- Broker tokens stay inside `app/providers/` (injected token maps are allowed).

### `DATA_MODE=mock|live` isolation

- Mock and live modes use separate TimescaleDB/Redis storage (separate database
  and Redis namespace or separate instances/volumes). Synthetic data must never
  enter live storage.
- Mock mode defaults to `MockTickProvider`; no broker credentials are required
  or sent.
- Live mode resolves mode-scoped `DATABASE_URL`/`REDIS_URL` settings and fails
  closed at startup if the target storage does not match the selected mode
  (for example, live mode pointing at mock storage).
- Broker credentials live only in `.env` (git-ignored); `.env.example` holds
  empty placeholders.

## 2. Market Data Provider Boundary

`MarketDataProvider` (`backend/app/providers/base.py`) is the strict ingestor
interface:

- `ticks() -> AsyncIterator[Tick]`: normalised live ticks; one connection per
  provider instance.
- `is_market_open() -> bool`: current session check via `MarketCalendar`.
- `provider_instruments()`: maps broker tokens to/from canonical
  `EXCHANGE:SYMBOL` instrument IDs. Persisted in `provider_instruments`; no
  broker token leaves the adapter.
- Historical candles are exposed through the same adapter boundary (a separate
  `HistoricalDataProvider` ABC is acceptable) and normalised to the `Candle`
  contract.

### Adapters

| Adapter | Role | Status / constraints |
|---|---|---|
| `mock_market` | Deterministic seeded ticks for mock mode | Existing |
| `upstox` | **Primary live/intraday adapter (Milestone 8)** | Zero-cost; market quotes, WebSocket, and Historical Candle V3 do not require a static IP. Supports `1–300m` / `1–5h` from Jan 2022 (`1-month` max chunk for `1–15m`) and daily+ from Jan 2000. Limits: `50 req/s`, `500/min`, `2,000/30 min`. Daily OAuth expiry `03:30 IST`; refresh/handle failure explicitly. |
| `angel_one` | Secondary/optional live adapter (Milestone 8) | SmartAPI isolated in `ingestor`. Some new SmartAPI apps require a Primary Static IPv4 even for market data (`apiconnect-v2.angelone.in`). Convert paise integers to rupees with `Decimal`, emit UTC timestamps, cache `OpenAPIScripMaster.json` daily, bridge the blocking `SmartWebSocketV2` thread into `asyncio`, chunk `ONE_MINUTE` history requests to `<= 30 days` at ~`3 req/s`. |
| FYERS Standard | Deferred | 100-symbol cap after Oct 2026 is below the 200-symbol target; do not use as primary WS feed. |
| Kite Connect / DhanHQ Data / TrueData | Deferred | Optional future paid adapters. |

`provider_instruments` currently has primary key `instrument_id` only. A
Milestone 8 Alembic migration changes the key to `(source, instrument_id)` so
multiple adapters can store tokens for the same canonical instrument.

## 3. Market Calendar (`Asia/Kolkata`)

- `data/sessions_nse.json` remains authoritative for intraday phase windows:
  pre-open, continuous, CAS, and post-close (including 2026 CAS rules and the
  post-7-Dec-2026 schedule).
- `exchange-calendars` (`XBOM` as the NSE/BSE proxy — `XNSE` does not exist)
  supplies a holiday/trading-day baseline **only through 2026-12-31**. `XBOM`
  coverage ends on `2026-12-31` and fails open in 2027
  (`get_next_trading_date()` returns `None`).
- For 2027+, local override files (`data/nse_holidays_<year>.json`) are
  mandatory. A year absent from `covered_years` raises an explicit
  `CalendarCoverageError`; no lookup may fail open or silently return "closed".
- Precedence: local override files win over `XBOM`; `XBOM` fills gaps only
  within its covered range through `2026-12-31`.
- Muhurat sessions are special sessions in the local override file and are
  never inferred from `XBOM`.
- `data/nse_holidays_2027.json` is verified from NSE circular 179/2026 dated
  2026-12-22 (`status: "verified"`, `covered_years: [2027]`, 10 weekday trading
  holidays). Muhurat Trading timings for 2027-10-29 are not yet notified by NSE
  and remain unloaded.
- Override file schema:

```json
{
  "schema_version": 1,
  "exchange": "NSE",
  "status": "verified | template",
  "covered_years": [2027],
  "holidays": [
    { "date": "YYYY-MM-DD", "name": "string", "type": "trading_holiday" }
  ],
  "muhurat_sessions": [
    {
      "date": "YYYY-MM-DD",
      "name": "string",
      "continuous": { "start": "HH:MM", "end": "HH:MM" },
      "source": "NSE circular"
    }
  ]
}
```

Keys beginning with `_` are documentation-only and ignored by the loader.

## 4. Official Daily Bars & Corporate Actions

- `eod_prices` stores official daily bars with `source` and `adjusted`.
- A day is closed once `eod_prices` has that date or after `16:00 IST`; prefer
  `eod_prices` for closed days, otherwise `candles_1d`.
- Never mix adjusted and unadjusted prices. `corporate_actions` records
  splits, bonuses, and dividends by `ex_date`; ratio semantics are fixed in the
  Milestone 6 migration and adjustment code. Splits/bonuses must adjust
  unadjusted series so drops never distort `1d` charts or backtests.
- `corporate_actions` gets a unique natural key
  `(instrument_id, ex_date, action_type)` in Milestone 6.
- The history route must return a consistent adjustment basis (adjusted vs
  unadjusted) and state it; any new response field changes the Pydantic contract
  and requires regenerating `frontend/src/contracts/` via
  `scripts/gen_contracts.sh`.

## 5. Off-Hours EOD Batch Sync

Location: `backend/scripts/eod_sync/` (Milestones 6–7).

- **Never** imported by `ingestor`, `processor`, or `api`; never writes
  `md:ticks`, `snap:*`, or `candles_1m`; runs only after market close or on
  explicit backfill commands.
- Idempotent upserts with a dataset/checksum ledger (SHA-256 `source_hash`,
  `run_at`, `status`) so reruns do not duplicate rows.
- Primary source: `BennyThadikaran/NseIndiaApi` (`pip install nse`, pinned in
  `backend/requirements-eod.txt`) for official bhavcopies + delivery data,
  corporate actions, quarterly results/shareholding/announcements, and
  point-in-time index constituent snapshots (to avoid survivorship bias).
- Optional companions: `jugaad-data` (NIFTY indices P/E, P/B, dividend yield,
  RBI/AMFI data, cached bhavcopy fallback) and `BennyThadikaran/BseIndiaApi`.
- `marketcalls/openchart` is forbidden in production containers; ad-hoc
  research only.
- Populates `eod_prices`, `corporate_actions`, fundamentals/periods/shareholding
  /announcements, and point-in-time index constituent tables. Missing schema
  objects arrive through Alembic migrations in Milestones 6–7.
- `eod_sync` writes only to live storage; mock mode keeps fixture/synthetic
  providers and is unaffected.

## 6. Frontend / Chart Extension Boundaries

- Existing rules remain: Dockview via `dockview-react`, CSS loaded once in
  `main.tsx`; Lightweight Charts v5 only `addSeries(CandlestickSeries |
  HistogramSeries, ...)` and `createSeriesMarkers(...)`; ISO UTC to Unix
  seconds; `Asia/Kolkata` formatters; modules never import sibling modules.
- `GP` drawing zones (Order Blocks, FVGs, liquidity) use the official
  Lightweight Charts Canvas primitive plugin pattern (reference:
  `tradingview/lightweight-charts` rectangle-drawing-tool example), not HTML
  overlays. Do not upgrade the pinned `lightweight-charts@5.3.0`.
- Optional MILESTONE 9 forecast overlay: dashed Lightweight Charts v5 series
  strictly **after** the last real candle timestamp, with an
  `EXPERIMENTAL FORECAST` badge. Forecasts are never written to `candles_1m` or
  `eod_prices`.

## 7. Optional Milestone 9 Modules (Isolated Environments)

All heavy/optional libraries stay out of `ingestor`, `processor`, and `api`.
Each module runs in its own venv/container with its own requirements file.

- `backend/backtest/`: reads closed candles from TimescaleDB read-only or
  `GET /api/v1/history/{id}` with corporate-action adjustments. Evaluate
  `vectorbt` (Apache-2.0 + Commons Clause; force next-bar fills — never default
  signal-bar close fills) **or** a pure-Python bar-by-bar simulator using the
  Indian 6-component fill cost model (`brokerage`, `STT`, `stamp duty`,
  exchange charges, `GST`, `slippage`), `T` close -> `T+1` open fills, and
  independent accounting recomputation tests. Use `quantstats` (`0.0.86`
  compatible) only for return-series tear sheets; `montecarlo` for drawdown
  order checks. Trade win rate/payoff/profit factor are computed separately
  from period stats.
- `backend/ml_forecast/`: isolated PyTorch worker with Redis job queue and
  Redis response cache. `NeoQuasar/Kronos-Tokenizer-base` +
  `NeoQuasar/Kronos-base` (102.3M, `max_context=512`; `Kronos-small` 24.7M
  fallback on CPU). Preserve individual Monte Carlo paths (median/mean,
  P10–P90 band, up/down counts), use IST market-calendar `y_timestamp`s, and
  log forecasts in a separate table for out-of-sample hit-rate/range-error
  scoring against trivial baselines.
- Intraday scanners (pure Python/SQL on closed bars and `snap:*`): Strength
  Board (`|ltp - day_open| / avg_daily_range_50d`, zeroed when dominant side
  <= 2x opposite side), closed-`candles_5m` Order Block + FVG/displacement +
  invalidation detector, sector-flow/breadth strip grouped from `snap:*`.

## 8. Reference-Only Repos — Do Not Install or Bundle

- `tradingview/lightweight-charts` rectangle-drawing-tool: pattern reference
  for Canvas primitives only.
- `marketcalls/openalgo` (AGPL-3.0): reference only for Angel One symbol
  quirks, TOTP auth, and rate-limit handling; never bundle its app or ZMQ stack.
- `joshyattridge/smart-money-concepts` (MIT): definitions reference only;
  known look-ahead bias in `swing_highs_lows` / `bos_choch` and streaming
  inconsistency. Any OB/FVG logic runs strictly on closed `candles_5m` rows.
- `Kaustubh-Rathi/nse-alpha-lab`: borrow SHA-256 dataset versioning,
  point-in-time universe checks, `T` close -> `T+1` open fills, Indian fill
  cost model, independent accounting recomputation tests.
- `Gaurav1112/nse-trading-lab` (MIT): borrow candle-freshness checks,
  stop-limit intraday fill rules, cost/IPFT breakdown, Monte Carlo trade-order
  shuffling and candle-jitter robustness tests.

## 9. Explicitly Skipped

`Backtrader` (unmaintained since Apr 2023), `pyfolio-reloaded` (minimal
maintenance), `nautilus_trader` (unless live tick execution enters scope),
fragmented `pandas-ta` forks, bundling `openalgo`, `marketcalls/openchart` in
production, and full Next.js terminal clones.

## 10. Dependency Policy

- Exact pins only (`==` in Python, exact versions in npm); no `^`/`~`.
- `backend/requirements.txt` stays hash-locked and minimal for the three core
  processes. `exchange-calendars` (with hashes regenerated for Python 3.12) is
  the only planned core addition; `ta-lib-python` is optional and only added
  after a prebuilt Linux wheel install passes inside the backend Docker image,
  using `talib.stream` on closed bars.
- Separate hash-locked files: `backend/requirements-eod.txt` (EOD sync),
  `backend/requirements-research.txt` (Milestone 9 backtest/scanners),
  `backend/requirements-ml.txt` (Milestone 9 forecast worker). None are
  installed into core process images.
- No unapproved `utils.py` / `helpers.ts` files; schema changes only through
  Alembic; generated frontend contracts are never hand-edited.
