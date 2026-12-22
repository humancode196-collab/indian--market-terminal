# Frontend Rules
- TS 6.0: explicit `"rootDir": "./src"` and `"types"`, no `baseUrl`, no `any`.
- Never hand-edit `src/contracts/`. Validate all WS frames with Zod.
- Always wrap `instrument_id` in `encodeURIComponent(...)` inside `src/data/rest.ts`.
- Lightweight Charts v5: ONLY `chart.addSeries(CandlestickSeries|HistogramSeries, ...)` and `createSeriesMarkers(...)`; convert ISO UTC -> Unix seconds; format axis/crosshair in `Asia/Kolkata`.
- Dockview: import from `dockview-react`; load CSS once in `src/main.tsx`.
- CSS-keyframe tick flashes only (no per-cell `useState` + `setTimeout`). Missing values = `—`; INR via `Intl.NumberFormat('en-IN')`. Modules never import sibling modules.
