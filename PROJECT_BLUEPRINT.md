# Master Project Blueprint: Indian Markets Terminal (MVP)

**Version:** 2.2 (All-in-One Spec, Architecture & Execution Plan)  
**Date:** 22 December 2026  
**Target Environment:** Local single-user workstation (Docker + Python 3.12 + Node.js 24 LTS)  
**Primary Broker (Milestone 8):** Angel One SmartAPI (personal read-only market data)  
**AI Coding Agent:** OpenCode

> **Agent Rule:** Read this entire file before writing any code. If anything in this blueprint is ambiguous or conflicts with an installed library, stop and ask. Do not guess, do not upgrade pinned versions, and do not create files outside the approved tree.

---

## 1. Scope & Compliance

A dense, dark-mode, keyboard-driven financial workstation for NSE/BSE equities and indices.

- **Users:** One person, running locally on `127.0.0.1`.
- **In Scope:** Watchlist, Market Monitor (`WEI`), Price Chart (`GP`), Company Description (`DES`), Equity Screener (`EQS`).
- **Out of Scope:** Order placement, multi-user access, public hosting, derivatives, raw tick storage, news.
- **Data Licensing:** Broker API data is strictly for the account holder's personal use. Do not expose it publicly or redistribute it. Multi-user or commercial hosting requires an exchange-authorised data vendor license and a separate design review.

---

## 2. Pinned Versions & Library Rules

Use **exact versions** (no `^` or `~`). Commit `package-lock.json` and a hash-locked Python requirements file. Do not upgrade anything without asking.

| Infrastructure | Version |
|---|---|
| TimescaleDB image | `timescale/timescaledb:2.32.3-pg17` |
| Redis image | `redis:8.12.2` |
| Python | `3.12` |
| Node.js | `24 LTS` |

| Backend (Runtime) | Version | Backend (Dev/Test) | Version |
|---|---|---|---|
| `fastapi` | `0.165.2` | `pytest` | `9.2.0` |
| `uvicorn[standard]` | `0.56.0` | `pytest-asyncio` | `0.26.0` |
| `pydantic` | `2.14.4` | `ruff` | `0.11.0` |
| `pydantic-settings` | `2.16.4` | `mypy` | `1.15.0` |
| `sqlalchemy[asyncio]` | `2.1.10` | | |
| `asyncpg` | `0.32.0` | | |
| `alembic` | `1.20.1` | | |
| `redis` | `8.2.0` | | |
| `httpx` | `0.29.0` | | |
| `websockets` | `15.0.1` | | |

| Frontend (Runtime) | Version | Frontend (Dev/Codegen) | Version |
|---|---|---|---|
| `react`, `react-dom` | `19.3.1` | `typescript` | `6.0.3` |
| `lightweight-charts` | `5.3.0` | `vite` | `8.4.1` |
| `dockview-react` | `8.11.1` | `@vitejs/plugin-react` | `6.3.1` |
| `zustand` | `5.1.0` | `tailwindcss`, `@tailwindcss/vite` | `4.3.5` |
| `zod` | `4.6.7` | `openapi-typescript` | `7.13.0` |
| `@tanstack/react-virtual` | `3.14.32` | `vitest` | `5.1.2` |
| | | `@types/node` | `24.0.0` |
| | | `@types/react`, `@types/react-dom` | `19.1.0` |

### Mandatory Library & Compiler Rules
- **Lightweight Charts v5:** Use `chart.addSeries(CandlestickSeries, options)` and `chart.addSeries(HistogramSeries, options, 1)` (pane index 1). **Never** use deprecated v4 methods (`addCandlestickSeries()`, `addHistogramSeries()`, `series.setMarkers()`). Use `createSeriesMarkers(series, markers)` for corporate action markers. Convert ISO-8601 UTC strings to **Unix seconds** (`UTCTimestamp`) and configure `localization.timeFormatter` + `timeScale.tickMarkFormatter` in `Asia/Kolkata` so intraday charts show `09:15` instead of UTC `03:45`.
- **Dockview:** Import strictly from `dockview-react` (never `dockview`). Import `dockview-react/dist/styles/dockview.css` once in `src/main.tsx`.
- **Tailwind CSS 4:** Use `@tailwindcss/vite` and CSS `@theme`. No `tailwind.config.js`.
- **TypeScript 6.0 Config:** TS 6.0 defaults `types` to `[]` and deprecates `baseUrl`. Explicitly set `"types": ["vite/client"]` (and `"node"` in `tsconfig.node.json`), `"rootDir": "./src"`, `"strict": true`, and `"noUncheckedSideEffectImports": true`. Never use `baseUrl` or `any`.
- **Angel One SmartAPI (Milestone 8 only):** Pin `smartapi-python==1.5.5` alongside its unlisted runtime dependencies: `pyotp`, `logzero`, and `websocket-client` (plus `pycryptodome` if required).

---

## 3. Exact Target File Tree

Do not create files outside this tree or add generic `utils.py` / `helpers.ts` dumping grounds without asking.

```text
/
├── PROJECT_BLUEPRINT.md              # This all-in-one master document
├── AGENTS.md                         # Repo-wide behavioral rules (always loaded)
├── opencode.jsonc                    # OpenCode instructions, model, reviewer subagent
├── Makefile                          # Single-command dev loop (up, migrate, check, backup)
├── .env.example                      # Empty template of all required env vars
├── .gitignore                        # Blocks .env, scrip master cache, frame dumps, volumes
│
├── .opencode/
│   └── commands/
│       └── verify.md                 # /verify slash command (ruff, mypy, pytest, tsc, vitest, build)
│
├── infrastructure/
│   ├── docker-compose.yml            # TimescaleDB 2.32.3-pg17 + Redis 8.12.2 (127.0.0.1, healthchecks, AOF)
│   └── redis.conf                    # appendonly yes, password auth
│
├── data/                             # Versioned, dated reference CSVs/JSONs (never hand-typed in code)
│   ├── instruments_nse.csv           # Canonical EXCHANGE:SYMBOL list (with source + date header)
│   ├── holidays_nse.csv              # Official exchange holidays & special sessions
│   ├── sessions_nse.json             # Valid-from session rules (pre-Aug 2026, 3 Aug 2026, 7 Dec 2026)
│   └── fixtures_fundamentals.json    # Synthetic DES/EQS fixture data (synthetic=true)
│
├── scripts/
│   ├── gen_contracts.sh              # Exports Pydantic JSON Schema -> frontend/src/contracts/
│   └── backup_db.sh                  # Timestamped pg_dump to local backup directory
│
├── backend/
│   ├── AGENTS.md                     # Backend-only rules (auto-loaded when editing /backend)
│   ├── pyproject.toml                # Tool configs (ruff, mypy, pytest)
│   ├── requirements.txt              # Hash-locked exact dependencies
│   ├── alembic.ini
│   ├── migrations/
│   │   ├── env.py
│   │   └── versions/
│   │       ├── 0001_init_timescale.py       # CREATE EXTENSION timescaledb, instruments, provider_instruments, watchlists
│   │       ├── 0002_candles_and_caggs.py    # candles_1m hypertable + 5m/15m/1d continuous aggregates (autocommit)
│   │       └── 0003_eod_and_fundamentals.py # eod_prices, corporate_actions, fundamentals tables
│   │
│   ├── app/
│   │   ├── core/
│   │   │   ├── settings.py           # Pydantic BaseSettings (DATA_MODE, DB, Redis, Angel One creds)
│   │   │   ├── logging.py            # Structured JSON logging with token redaction filter
│   │   │   └── calendar.py           # IST market calendar, CAS rules, holiday & session checks
│   │   │
│   │   ├── contracts/                # SOURCE OF TRUTH for all payloads (zero DB/Redis imports)
│   │   │   ├── market.py             # Tick, Quote, Candle, CorporateAction
│   │   │   ├── fundamentals.py       # StatementPeriod, Fundamentals, ScreenerRow
│   │   │   ├── watchlist.py          # Watchlist, WatchlistItem
│   │   │   ├── ws.py                 # WS client/server envelopes (v=1)
│   │   │   └── export_schema.py      # CLI script emitting combined JSON Schema for frontend codegen
│   │   │
│   │   ├── db/
│   │   │   ├── engine.py             # Async SQLAlchemy engine & session factory
│   │   │   ├── models.py             # ORM table definitions
│   │   │   └── repositories/
│   │   │       ├── instruments.py    # Instrument lookup, search, CSV loader
│   │   │       ├── candles.py        # 1m batch upsert, history query (eod_prices + caggs merge)
│   │   │       ├── fundamentals.py   # DES query + EQS DB side
│   │   │       └── watchlists.py     # Watchlist CRUD
│   │   │
│   │   ├── providers/                # Isolated external adapters (broker tokens NEVER leave here)
│   │   │   ├── base.py               # MarketDataProvider & FundamentalsProvider ABCs
│   │   │   ├── mock_market.py        # Seeded deterministic MockTickProvider
│   │   │   ├── replay_market.py      # Fast-forward ReplayProvider for recorded frames
│   │   │   ├── fixture_fundamentals.py # FixtureFundamentalsProvider (synthetic=true)
│   │   │   └── angelone/             # Milestone 8 only
│   │   │       ├── auth.py           # Client code + MPIN + pyotp TOTP morning login
│   │   │       ├── scrip_master.py   # Daily OpenAPIScripMaster.json fetch + atomic local cache
│   │   │       ├── ws_adapter.py     # SmartWebSocketV2 thread -> asyncio bridge, paise/ms decode, --record
│   │   │       └── historical.py     # Rate-limited (1–2 req/s) getCandleData backfill
│   │   │
│   │   ├── ingestor/
│   │   │   └── main.py               # Process 1: runs active MarketDataProvider -> XADD md:ticks
│   │   │
│   │   ├── processor/
│   │   │   ├── main.py               # Process 2: XREADGROUP loop, pending reclaim, SIGTERM flush
│   │   │   ├── lua_snapshot.lua      # Atomic seq + last_stream_id + last_cum_volume + HSET + PUBLISH
│   │   │   ├── candle_builder.py     # 1m OHLCV builder + cum_volume delta math + late-tick guard
│   │   │   └── redis_store.py        # Lua loader, snapshot reader, XACK batch coordinator
│   │   │
│   │   └── api/                      # Process 3: Read-only market data API (never writes ticks/candles)
│   │       ├── main.py               # FastAPI app, lifespan, CORS/Origin checks
│   │       ├── ws_hub.py             # Single shared Redis subscriber, 150ms coalescer, slow-client drop
│   │       └── routes/
│   │           ├── health.py         # /api/v1/health/live & /ready
│   │           ├── instruments.py    # /api/v1/instruments?q=
│   │           ├── history.py        # /api/v1/history/{instrument_id}
│   │           ├── fundamentals.py   # /api/v1/fundamentals/{instrument_id}
│   │           ├── screener.py       # /api/v1/screener (joins DB + live Redis snap:*)
│   │           ├── watchlists.py     # /api/v1/watchlists
│   │           └── ws.py             # /ws/market-data
│   │
│   └── tests/
│       ├── conftest.py               # Isolated test DB/Redis fixtures
│       ├── unit/                     # calendar, candle_builder, contracts, angelone packet decode
│       └── integration/              # crash-replay, TimescaleDB cagg chunk match, WS race & slow-client
│
└── frontend/
    ├── AGENTS.md                     # Frontend-only rules (auto-loaded when editing /frontend)
    ├── package.json                  # Exact versions (no ^ or ~)
    ├── package-lock.json
    ├── tsconfig.json                 # TS 6.0: explicit rootDir "./src", explicit "types", no baseUrl
    ├── vite.config.ts                # @vitejs/plugin-react + @tailwindcss/vite
    ├── index.html
    └── src/
        ├── main.tsx                  # Imports dockview-react/dist/styles/dockview.css once
        ├── index.css                 # Tailwind 4 @import + @theme tokens (#0A0A0A, #FF9900, JetBrains Mono)
        ├── contracts/                # AUTO-GENERATED ONLY — NEVER HAND-EDIT
        │   ├── schema.d.ts           # Generated TypeScript types
        │   └── validators.ts         # Zod v4 schemas matching backend contracts
        ├── lib/
        │   ├── format.ts             # Intl.NumberFormat('en-IN'), Cr/L units, "—" for nulls
        │   ├── time.ts               # ISO UTC -> Unix seconds + Asia/Kolkata chart formatters
        │   └── hotkeys.ts            # Input-safe '/' and Esc focus guards
        ├── data/
        │   ├── rest.ts               # Single fetch wrapper (enforces encodeURIComponent on instrument_id)
        │   ├── wsClient.ts           # Single shared WS, ref-counted subs, backoff+jitter, visibilitychange wake
        │   └── quoteStore.ts         # Zustand store (per-instrument selectors, seq monotonicity, heartbeat age)
        ├── shell/
        │   ├── TerminalShell.tsx     # Top bar + TickerTape + DockviewReact + STALE/MOCK banners
        │   ├── CommandBar.tsx        # <GO> input + autocomplete
        │   ├── commandParser.ts      # Pure parser ([EXCHANGE:]TICKER FUNCTION | FUNCTION) + unit tests
        │   ├── TickerTape.tsx        # NIFTY50, SENSEX, BANKNIFTY strip
        │   ├── dockLayout.ts         # localStorage persistence with schema version + fallback reset
        │   └── linkStore.ts          # Zustand store for colored pane link groups (None/Amber/Cyan/Magenta)
        └── modules/                  # Isolated panel views (NEVER import sibling modules)
            ├── wei/                  # Market Monitor (virtualized gainers/losers/indices)
            ├── watchlist/            # Persistent DB-backed watchlist
            ├── gp/                   # Lightweight Charts v5 (CandlestickSeries + pane-1 Histogram + markers)
            ├── des/                  # Company profile + 8Q table + SAMPLE DATA badge
            └── eqs/                  # Virtualized filterable screener
```

---

## 4. System Architecture & Strict Import Matrix

### One-Way Data Flow

```text
[Broker WS / Mock / Replay]
           │
           ▼  (Process 1: ingestor)
    Redis Stream: md:ticks  (XADD MAXLEN ~ 2000000, AOF enabled)
           │
           ▼  (Process 2: processor — consumer group, single writer)
    ┌──────┴──────────────────────────────────────┐
    │ 1. Lua Script (atomic):                     │
    │    check last_stream_id -> seq++            │
    │    HSET snap:{id} + PUBLISH md:live:{id}    │
    │ 2. In-memory 1m candle builder              │
    │    (cum_volume delta, IST session filter)   │
    │ 3. Every 2s / minute close / SIGTERM:       │
    │    Upsert candles_1m -> COMMIT -> XACK      │
    └──────┬─────────────────────────┬────────────┘
           │                         │
           ▼                         ▼
    Redis Hash + Pub/Sub      TimescaleDB (candles_1m
    (snap:*, md:live:*)       -> 5m/15m/1d caggs + eod_prices)
           │                         │
           └────────────┬────────────┘
                        ▼  (Process 3: api — READ-ONLY for market data)
              FastAPI REST (/api/v1/*) + WS Hub (/ws/market-data)
              (1 shared Redis consumer, 150ms coalescer, slow-client drop)
                        │
                        ▼
        React + Zustand (single WS, Zod validation, ref-counted subs)
                        │
        ┌───────────────┼───────────────┐
        ▼               ▼               ▼
   WEI / EQS / WL    GP (LWC v5)       DES
   (virtualized)    (IST formatted)  (en-IN / "—")
```

### Strict Import & Responsibility Matrix
The `reviewer` subagent MUST fail any diff that violates a row:

| Module / Layer | Allowed to Import | Strictly Forbidden |
|---|---|---|
| `backend/app/contracts` | Stdlib, `pydantic` only | Importing `db`, `redis`, `fastapi`, `providers`, or `processor` |
| `backend/app/providers` | `contracts`, `core`, broker SDKs | Importing `db` (except injected token map), `api`, or `processor`; leaking broker tokens outside `providers/` |
| `backend/app/processor` | `contracts`, `core`, `db` | Importing `api` or `providers`; non-atomic `HSET`+`PUBLISH` outside `lua_snapshot.lua`; `XACK` before Postgres `COMMIT` |
| `backend/app/api` | `contracts`, `core`, `db` (read + watchlists write), Redis read/sub | Importing `providers` or `processor`; writing to `candles_1m`, `md:ticks`, or `snap:*` |
| `frontend/src/contracts` | Auto-generated only | Hand-editing any file in this directory |
| `frontend/src/data` | `contracts`, `lib`, `zustand`, `zod` | Importing React UI components, `modules/`, or `shell/` |
| `frontend/src/modules/*` | `contracts`, `data`, `lib`, `shell/linkStore` | Importing sibling modules (`gp` importing `wei`), raw `new WebSocket()`, raw `fetch()`, or hardcoded mock financials |

---

## 5. Processes, Delivery Rules & Data Contracts

### Processes
1. **`ingestor`:** One provider connection. Normalises frames to `Tick`, writes `XADD md:ticks MAXLEN ~ 2000000` (~33 min buffer at 1,000 ticks/sec).
2. **`processor`:** Single instance reading `md:ticks` via consumer group `processor`.
   - On start, reclaims pending entries (`XAUTOCLAIM` / `XREADGROUP 0`) before reading new entries (`>`).
   - Executes `lua_snapshot.lua` atomically on `snap:{instrument_id}`: checks `entry_id > last_stream_id` (idempotent crash replay), increments `seq`, computes `cum_volume` delta from persisted `last_cum_volume` (resetting each trading day), updates `snap:{instrument_id}`, and runs `PUBLISH md:live:{instrument_id}` with the exact same `Quote`.
   - Buffers 1-minute candles alongside the exact list of contributing Redis `entry_id`s, upserts to TimescaleDB every 2s / minute close / `SIGTERM`, and calls `XACK` **only for the entry IDs in that committed batch**.
   - Redis runs with `appendonly yes`. Snapshots have no expiry so last values show after close.
3. **`api`:** FastAPI REST + `/ws/market-data`. Never writes market data.

### Data Contracts
- `instrument_id`: `EXCHANGE:SYMBOL` validated against `^(NSE|BSE):[A-Z0-9&-]+$` (allows `NSE:M&M`, `NSE:BAJAJ-AUTO`). All frontend REST calls MUST wrap `instrument_id` in `encodeURIComponent(...)`.
- Broker tokens live in `provider_instruments` and never leave `app/providers/`.
- Prices are `NUMERIC(18,4)` in Postgres and `Decimal` in Python (never raw `float`).
- Candle volume is the **difference** between successive `cum_volume` values (negative delta = `0`; first tick with no baseline = `0`; late ticks older than last flushed minute are counted/logged, not merged).

```python
class Tick(BaseModel):
    instrument_id: str
    ltp: Decimal
    prev_close: Decimal | None
    cum_volume: int | None        # day's cumulative volume, None for indices
    exchange_ts: AwareDatetime    # UTC
    received_ts: AwareDatetime    # UTC

class Quote(Tick):
    seq: int
    change: Decimal | None        # ltp - prev_close
    change_pct: Decimal | None
    day_open: Decimal | None
    day_high: Decimal | None
    day_low: Decimal | None

class StatementPeriod(BaseModel):
    period_end: date
    period_type: Literal["quarter", "year"]
    basis: Literal["consolidated", "standalone"]
    audited: bool | None
    revenue: Decimal | None          # INR, full units, not crore
    operating_profit: Decimal | None # often N/A for banks
    net_profit: Decimal | None
    diluted_eps: Decimal | None
    total_equity: Decimal | None
    total_debt: Decimal | None

class Fundamentals(BaseModel):
    instrument_id: str
    name: str
    isin: str
    sector: str | None
    description: str | None
    market_cap: Decimal | None
    pe_ttm: Decimal | None
    roe_ttm_pct: Decimal | None
    week52_high: Decimal | None
    week52_low: Decimal | None
    periods: list[StatementPeriod]   # newest first, up to 8 quarters
    source: str
    as_of: AwareDatetime
    synthetic: bool
```

- `pe_ttm` = live `ltp` (or `as_of` close) / sum of last 4Q **split-adjusted** diluted EPS (`null` if $\le 0$ or spans an unadjusted split/bonus).
- `roe_ttm_pct` = last 4Q net profit / average(opening, closing equity) $\times 100$ (`null` if missing).
- Never mix consolidated and standalone figures. Missing = `null` (renders as `—`, never `0`). MVP uses `FixtureFundamentalsProvider` (`synthetic=true`) with a visible `SAMPLE DATA` badge.

---

## 6. Database Schema (TimescaleDB) & Market Calendar

All schema changes go through Alembic. Migration 1 MUST run `CREATE EXTENSION IF NOT EXISTS timescaledb;` before `create_hypertable`. Run continuous aggregate SQL inside `autocommit_block()`.

```sql
CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE candles_1m (
  instrument_id text          NOT NULL,
  time          timestamptz   NOT NULL,
  open          numeric(18,4) NOT NULL,
  high          numeric(18,4) NOT NULL,
  low           numeric(18,4) NOT NULL,
  close         numeric(18,4) NOT NULL,
  volume        bigint        NOT NULL DEFAULT 0,
  PRIMARY KEY (instrument_id, time)
);
SELECT create_hypertable('candles_1m', by_range('time', INTERVAL '7 days'));

CREATE MATERIALIZED VIEW candles_5m
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT instrument_id, time_bucket(INTERVAL '5 minutes', time) AS time,
       first(open, time) AS open, max(high) AS high, min(low) AS low,
       last(close, time) AS close, sum(volume)::bigint AS volume
FROM candles_1m GROUP BY 1, 2 WITH NO DATA;

CREATE MATERIALIZED VIEW candles_15m
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT instrument_id, time_bucket(INTERVAL '15 minutes', time) AS time,
       first(open, time) AS open, max(high) AS high, min(low) AS low,
       last(close, time) AS close, sum(volume)::bigint AS volume
FROM candles_5m GROUP BY 1, 2 WITH NO DATA;

CREATE MATERIALIZED VIEW candles_1d
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT instrument_id, time_bucket(INTERVAL '1 day', time, 'Asia/Kolkata') AS time,
       first(open, time) AS open, max(high) AS high, min(low) AS low,
       last(close, time) AS close, sum(volume)::bigint AS volume
FROM candles_15m GROUP BY 1, 2 WITH NO DATA;

SELECT add_continuous_aggregate_policy('candles_5m',
  start_offset => INTERVAL '7 days', end_offset => INTERVAL '5 minutes', schedule_interval => INTERVAL '1 minute');
SELECT add_continuous_aggregate_policy('candles_15m',
  start_offset => INTERVAL '7 days', end_offset => INTERVAL '15 minutes', schedule_interval => INTERVAL '5 minutes');
SELECT add_continuous_aggregate_policy('candles_1d',
  start_offset => INTERVAL '14 days', end_offset => INTERVAL '1 day', schedule_interval => INTERVAL '1 hour');
```

- **TimescaleDB `#10296` Guard:** Milestone 3 tests MUST assert `candles_1d` row counts and OHLCV totals directly against raw `candles_1m` across multi-day chunk boundaries (both materialized and real-time inside `end_offset`).
- **Official Daily Bars & Watchlists:** Store official daily bars in `eod_prices` (`source`, `adjusted`). A day is **closed** once `eod_prices` has that date or after `16:00 IST`; prefer `eod_prices` for closed days, else `candles_1d`. Never mix adjusted and unadjusted prices; record splits/bonuses in `corporate_actions`. Persist user watchlists in `watchlists` + `watchlist_items`.
- **Market Calendar (`Asia/Kolkata`):** Load from `/data/sessions_nse.json` and `/data/holidays_nse.csv`:
  - **Before 3 Aug 2026:** continuous `09:15–15:30 IST`.
  - **3 Aug 2026 – 6 Dec 2026:** CAS launch (CAS stocks halted continuous at `15:15`, auction `15:15–15:35`).
  - **From 7 Dec 2026:** pre-open `09:00–09:15`, continuous `09:15–15:30`, CAS `15:30–15:40` (indices freeze at `15:30`, post official close ~`15:38–15:40`), post-close `15:50–16:00`. *(Note: 8 Feb 2027 introduces unexecuted limit/iceberg carry-forward into CAS.)*
  - Continuous-session ticks build candles; auction/index-close/post-close prints update quote and daily close only (no stray `15:40` intraday `1m` bar).

---

## 7. API, Frontend & Angel One Operational Rules

### API & WebSocket (`/api/v1` & `/ws/market-data`)
- **WS Subscribe Flow:** Start live sub → buffer → read `snap:*` → send `snapshot` → flush buffered quotes with higher `seq`. Coalesce every **150 ms** (single throttle boundary). Bounded slow-client buffer (disconnect if send > 5s). Heartbeat (`status`) every 5s. Limit 200 subs/socket. Check `Origin` header.
- **REST Routes:** `GET /instruments?q=`, `GET /history/{instrument_id}?interval=1m|5m|15m|1d&from=&to=&limit=` (max 5000), `GET /fundamentals/{instrument_id}`, `GET /screener` (joins DB fundamentals with live Redis `snap:*` quotes), `CRUD /watchlists`, `GET /health/live`, `GET /health/ready`.

### Frontend UX & Performance
- **Theme:** `#0A0A0A` background, `#262626` 1px borders, `#FF9900` amber accent, self-hosted `JetBrains Mono`, `tabular-nums`, 24px rows. Format INR with `Intl.NumberFormat('en-IN')` (`Cr`/`L`).
- **Tick Flashes:** Sign/arrow + green/red, 200ms CSS keyframe/ref flash (never per-cell `useState` + `setTimeout`), disabled under `prefers-reduced-motion`.
- **Resilience:** Validate every WS frame with Zod; drop non-newer `seq` (except `snapshot`). Show `STALE` if no heartbeat for 15s, `MOCK` banner in mock mode. Add `document.visibilitychange` wake-up listener to force WS reconnect and reload `GP` history after laptop sleep.
- **Navigation & Workspace:** `<GO>` grammar `[EXCHANGE:]TICKER FUNCTION` or `FUNCTION` (defaults to NSE). `/` focuses `<GO>` only when no input/textarea/select/contentEditable has focus; `Esc` closes suggestions then blurs. `Enter` opens new tab; `Ctrl/Cmd+Enter` replaces active tab. Persist Dockview layout in `localStorage` with schema version + fallback. Include colored linked pane groups (`None`/`Amber`/`Cyan`/`Magenta`).

### Modes, Security & Angel One SmartAPI (Milestone 8)
- `DATA_MODE=mock|live` uses separate DB/Redis volumes; synthetic data never enters live storage. Bind all ports to `127.0.0.1`. Secrets live only in `.env` (git-ignored).
- **Angel One SmartAPI Specifics:**
  - Portal requires a Primary Static IPv4 on all SmartAPI apps (even read-only market data).
  - Morning login uses Client Code + MPIN + TOTP (`pyotp`, requires NTP-synced OS clock); tokens expire at `00:00` midnight daily — emit `AUTH_EXPIRED` on 401/403.
  - `SmartWebSocketV2` runs on a synchronous `websocket-client` thread — bridge into `asyncio` via `loop.call_soon_threadsafe`.
  - Divide WS paise integers by `100` using `Decimal`; convert `exchange_timestamp` ms to UTC. Index tokens use `999xxxxx` (`AMXIDX`, volume = `0`).
  - Cache `OpenAPIScripMaster.json` locally once per day with atomic swap (fallback to yesterday's file on `503`).
  - Limits: 3 WS connections, 1,000 tokens/session; throttle `getCandleData` conservatively to **1–2 req/s** (30-day max per `1m` call, 5,000/day cap). Include `--record` flag and `ReplayProvider`.

---

## 8. OpenCode Guardrail Configs (Milestone 0)

### `opencode.jsonc` (Repo Root)
```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "instructions": ["PROJECT_BLUEPRINT.md"],
  "agents": {
    "reviewer": {
      "description": "Read-only auditor checking diffs against PROJECT_BLUEPRINT.md",
      "mode": "subagent",
      "system": "Audit git diff strictly against PROJECT_BLUEPRINT.md. Check file placement, import boundaries, pinned versions, v4 LWC APIs, unencoded instrument_id paths, and missing tests. Do not edit files.",
      "permissions": [{ "action": "edit", "resource": "*", "effect": "deny" }]
    }
  }
}
```

### `AGENTS.md` (Repo Root)
```markdown
# Project Rules
- Read `PROJECT_BLUEPRINT.md` before every milestone. If anything conflicts with an installed package, stop and ask.
- Edit ONLY files allowed for the current milestone in Section 9. State a concise file-by-file plan before editing.
- Never upgrade pinned versions or use `^`/`~`. Never create unapproved `utils.py`/`helpers.ts` files.
- Never read or print `.env` secrets. Run `/verify` and invoke `@reviewer` before reporting a milestone done.
```

### `backend/AGENTS.md`
```markdown
# Backend Rules
- Use `Decimal` + `NUMERIC(18,4)` for all prices/ratios; never raw `float`.
- Schema changes via Alembic only; run continuous aggregates in `autocommit_block()`.
- `processor` updates snapshots + publishes atomically via `lua_snapshot.lua`; `XACK` only after Postgres `COMMIT`; flush on `SIGTERM`/`SIGINT`.
- `api` is read-only for market data; broker tokens never leave `app/providers/`.
- Angel One: bridge `SmartWebSocketV2` sync callbacks via `loop.call_soon_threadsafe`, paise ÷ 100 (`Decimal`), ms -> UTC, local `OpenAPIScripMaster.json` cache, `1–2 req/s` historical throttle.
```

### `frontend/AGENTS.md`
```markdown
# Frontend Rules
- TS 6.0: explicit `"rootDir": "./src"` and `"types"`, no `baseUrl`, no `any`.
- Never hand-edit `src/contracts/`. Validate all WS frames with Zod.
- Always wrap `instrument_id` in `encodeURIComponent(...)` inside `src/data/rest.ts`.
- Lightweight Charts v5: ONLY `chart.addSeries(CandlestickSeries|HistogramSeries, ...)` and `createSeriesMarkers(...)`; convert ISO UTC -> Unix seconds; format axis/crosshair in `Asia/Kolkata`.
- Dockview: import from `dockview-react`; load CSS once in `src/main.tsx`.
- CSS-keyframe tick flashes only (no per-cell `useState` + `setTimeout`). Missing values = `—`; INR via `Intl.NumberFormat('en-IN')`. Modules never import sibling modules.
```

### `.opencode/commands/verify.md`
```markdown
---
description: Run all backend and frontend verification checks
---
Review the raw output of all automated checks below and fix any failures before reporting done.

Backend lint & types:
!`cd backend && ruff check . && mypy app`

Backend tests:
!`cd backend && pytest -q`

Frontend types, unit tests, and production build:
!`cd frontend && npx tsc --noEmit && npm run test -- --run && npm run build`
```

---

## 9. Phase 0 Pre-Flight & Milestone 0–8 Execution Plan

### Phase 0: Pre-Flight Checklist (Before Any Code)
- [ ] Verify Angel One SmartAPI portal access & Primary Static IPv4 today; enable TOTP (`pyotp`) and confirm OS NTP clock sync.
- [ ] Confirm 16 GB+ RAM (or plan lightweight VPS for DB/Redis) and lock backend topology (3-process vs. 1-process).
- [ ] Initialize Git with `.gitignore` blocking `.env`, `OpenAPIScripMaster.json`, frame dumps, and Docker volumes.

### Milestone Roadmap, File Ownership & Hard Pass/Fail Gates

| # | Allowed Files to Create / Edit | Hard Pass/Fail Gate (Must Pass Before Moving On) |
|---|---|---|
| **0** | `.gitignore`, `.env.example`, `Makefile`, `opencode.jsonc`, `AGENTS.md`, `backend/AGENTS.md`, `frontend/AGENTS.md`, `.opencode/commands/verify.md`, `scripts/backup_db.sh` | `/verify` executes cleanly; `git status` ignores `.env` & volumes |
| **1** | `infrastructure/*`, `backend/pyproject.toml`, `requirements.txt`, `alembic.ini`, `migrations/*`, `app/core/{settings,logging}.py`, `app/db/{engine,models}.py`, `repositories/instruments.py`, `data/instruments_nse.csv`, `api/routes/health.py` | Migrations apply to empty DB (`timescaledb` enabled); `/api/v1/health/ready` returns `200`; `pg_dump` backup succeeds |
| **2** | `app/contracts/*`, `app/core/calendar.py`, `data/{holidays_nse.csv,sessions_nse.json}`, `app/providers/{base,mock_market}.py`, `app/ingestor/main.py`, `scripts/gen_contracts.sh`, `frontend/src/contracts/*` | Same mock seed gives identical ticks; calendar tests pass across pre-Aug, 3 Aug–6 Dec, and post-7 Dec 2026; TS contracts generate cleanly |
| **3** | `app/processor/*`, `app/db/repositories/candles.py`, processor & cagg tests | Kill-and-restart causes zero duplicate quotes or volume drift; `candles_5m`/`15m`/`1d` match raw `candles_1m` across multi-day chunk boundaries |
| **4** | `app/api/{main,ws_hub}.py`, `routes/{instruments,history,watchlists,ws}.py`, `repositories/watchlists.py`, API/WS tests | Snapshot/update race test, slow-client 5s disconnect test, and `NSE:M&M` URL-encoding test all pass |
| **5** | `frontend/` root configs, `src/lib/*`, `src/data/*`, `src/shell/*`, `src/modules/{wei,watchlist}/*` | Parser, reconnect & TS 6.0 checks pass; **Benchmark:** 200 symbols × 5 ticks/s, `<500 ms` median tick-to-screen, flat memory over 1 hour |
| **6** | `frontend/src/modules/gp/*` + Playwright smoke check | History & live bar agree after reconnect; stale REST response ignored; Playwright confirms `<canvas>` renders with zero console errors |
| **7** | `data/fixtures_fundamentals.json`, `providers/fixture_fundamentals.py`, `repositories/fundamentals.py`, `routes/{fundamentals,screener}.py`, `frontend/src/modules/{des,eqs}/*` | Missing values render as `—`; consolidated/standalone & split-EPS tests pass; live `change_min`/`change_max` screener filters pass |
| **8** | `app/providers/angelone/*`, `app/providers/replay_market.py`, recorded-frame contract tests | Contract tests pass on recorded frames; 3–5 liquid stocks cross-checked against Angel One app; full live session runs with gap report |

### Daily OpenCode Execution Loop
1. **Fresh Session:** Start a brand-new OpenCode session for each milestone.
2. **Plan First:** *"Read `PROJECT_BLUEPRINT.md`. Give me a concise file-by-file plan for Milestone X only—do not edit files yet."*
3. **Build Atomically:** Implement one slice per turn (never DB + UI in the same turn).
4. **Verify & Audit:** Run `/verify`, fix all errors, then run `@reviewer` on `git diff`.
5. **Commit & Tag:** One clean Git commit per milestone (`milestone-0-setup`, `milestone-1-infra`, etc.).

### Optional ₹0 Post-MVP Upgrades (After Milestone 8)
1. **NSE EOD Delivery % Loader:** Parse daily `sec_bhavdata_full` CSVs after close to auto-populate `eod_prices` and add 20-day delivery % spikes to `EQS`.
2. **Read-Only Portfolio Overlay (`PORT`):** Call Angel One's `getAllHolding` / `getPosition` for live P&L and average buy-price lines on `GP`.
3. **5-Level Market Depth (`DOM`):** Display best-5 bid/ask depth from WebSocket 2.0 alongside `GP`.
4. **Desktop Price Alerts:** Local browser/sound alerts triggered on live Zustand quote updates.