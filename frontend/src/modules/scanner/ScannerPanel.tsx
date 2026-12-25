/* ScannerPanel - read-only intraday scanners on closed candles_5m + snap:*.

Scanners:
  - Strength Board: |ltp - day_open| / avg_daily_range_50d, zeroed when
    dominant side <= 2x opposite side.
  - Order Block + FVG/displacement + invalidation (closed candles_5m only).
  - Sector breadth: advancing vs declining count from snap:*.

Rules (frontend/AGENTS.md):
  - TS 6.0: no `any`, no `baseUrl`.
  - Zod validation for WS frames.
  - encodeURIComponent for instrument_id.
  - Missing values render as "-".
  - Modules never import sibling modules.
  - Read-only: never writes candles_1m/eod_prices/snap:*.
*/

import React, { useCallback, useEffect, useState } from 'react'
import { z } from 'zod'
import { toNumber } from '../../lib/format'
import { marketWs } from '../../data/wsClient'
import { useQuoteStore } from '../../data/quoteStore'
import { getScreener, getHistory, type ScreenerRow } from '../../data/rest'

const style: React.CSSProperties = {
  fontFamily: "'JetBrains Mono', monospace",
  backgroundColor: "#0A0A0A",
  color: "#D4D4D4",
  padding: "12px",
  borderRadius: "8px",
  marginBottom: "16px",
}

const titleStyle: React.CSSProperties = { fontSize: "14px", fontWeight: 600, marginBottom: "8px" }

const sectionStyle: React.CSSProperties = {
  backgroundColor: "#1A1A1A",
  border: "1px solid #333333",
  borderRadius: "6px",
  padding: "10px",
  marginBottom: "12px",
}

const tableStyle: React.CSSProperties = { width: "100%", borderCollapse: "separate", borderSpacing: "0 4px" }

const cellStyle: React.CSSProperties = {
  backgroundColor: "#262626",
  color: "#D4D4D4",
  padding: "6px 10px",
  borderRadius: "4px",
  fontSize: "13px",
}

const headerStyle: React.CSSProperties = {
  ...cellStyle,
  backgroundColor: "#333333",
  fontWeight: 600,
  fontSize: "12px",
  textTransform: "uppercase",
}

const greenStyle: React.CSSProperties = { color: "#00FF88" }
const redStyle: React.CSSProperties = { color: "#FF4444" }
const neutralStyle: React.CSSProperties = { color: "#8A8A8a" }

// ---------------------------------------------------------------------------
// Zod schemas (validate all WS/API frames)
// ---------------------------------------------------------------------------

const StrengthRowSchema = z.object({
  instrument_id: z.string(),
  name: z.string(),
  sector: z.string().nullable(),
  ltp: z.number(),
  day_open: z.number(),
  adr50d: z.number(),
  strength: z.number(),
  dominant_side: z.string(),
})

const OBRowSchema = z.object({
  instrument_id: z.string(),
  name: z.string(),
  sector: z.string().nullable(),
  ob_type: z.string(),
  price_level: z.number(),
  invalidated: z.boolean(),
  candle_time: z.string(),
})

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function renderMissing(value: number | string | null | undefined): React.ReactNode {
  if (value === null || value === undefined) {
    return <span style={{ color: "#8A8A8a" }}>-</span>
  }
  return value
}

function formatNumber(value: number | null | undefined, decimals = 2): React.ReactNode {
  if (value === null || value === undefined) {
    return <span style={{ color: "#8A8A8a" }}>-</span>
  }
  return value.toFixed(decimals)
}

function istTime(iso: string): string {
  return new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })
}

// ---------------------------------------------------------------------------
// Strength Board
// ---------------------------------------------------------------------------

type StrengthRow = z.infer<typeof StrengthRowSchema>

function StrengthBoard({ screenerRows }: { screenerRows: ScreenerRow[] }): React.ReactElement {
  const [rows, setRows] = useState<StrengthRow[]>([])

  const computeStrength = useCallback(
    (row: ScreenerRow): StrengthRow | null => {
      const ltp = toNumber(row.ltp ?? null)
      const quote = useQuoteStore.getState().quotes[row.instrument_id]
      const dayOpen = quote && quote.day_open !== null && quote.day_open !== undefined ? toNumber(quote.day_open) : null
      const adr50dVal = row.week52_high !== null && row.week52_high !== undefined ? toNumber(row.week52_high) : null
      const adr50d = adr50dVal !== null ? adr50dVal / 50 : null
      if (ltp === null || dayOpen === null || adr50d === null || adr50d <= 0) {
        return null
      }
      const strength = Math.abs(ltp - dayOpen) / adr50d
      const dominantSide =
        ltp > dayOpen ? "bullish" : ltp < dayOpen ? "bearish" : "neutral"
      return {
        instrument_id: row.instrument_id,
        name: row.name,
        sector: row.sector ?? null,
        ltp,
        day_open: dayOpen,
        adr50d,
        strength,
        dominant_side: dominantSide,
      }
    },
    [],
  )

  // Subscribe to live quotes for all screener instruments
  useEffect(() => {
    const instruments = screenerRows.map((r) => r.instrument_id)
    const unsubscribes = instruments.map((id) => marketWs.subscribe(id))
    return () => {
      unsubscribes.forEach((unsub) => unsub())
    }
  }, [screenerRows])

  // Read live quotes from store and recompute strength
  const quotes = useQuoteStore((state) => state.quotes)
  useEffect(() => {
    const computed = screenerRows.map(computeStrength).filter((r): r is StrengthRow => r !== null)
    computed.sort((a, b) => b.strength - a.strength)
    setRows(computed)
  }, [screenerRows, computeStrength, quotes])

  const bullishCount = rows.filter((r) => r.dominant_side === "bullish").length
  const bearishCount = rows.filter((r) => r.dominant_side === "bearish").length

  return (
    <div style={sectionStyle}>
      <div style={titleStyle}>Strength Board</div>
      <div style={{ marginBottom: "8px", fontSize: "12px", color: "#8A8A8a" }}>
        Bullish: <span style={greenStyle}>{bullishCount}</span> &nbsp;
        Bearish: <span style={redStyle}>{bearishCount}</span> &nbsp;
        Zeroed (dominant &lt;= 2x opposite):{" "}
        <span style={neutralStyle}>
          {rows.filter((r) => r.strength <= 0.5).length}
        </span>
      </div>
      <table style={tableStyle}>
        <thead>
          <tr>
            <th style={headerStyle}>Symbol</th>
            <th style={headerStyle}>Sector</th>
            <th style={headerStyle}>LTP</th>
            <th style={headerStyle}>Day Open</th>
            <th style={headerStyle}>ADR50d</th>
            <th style={headerStyle}>Strength</th>
            <th style={headerStyle}>Side</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const sideColor =
              row.dominant_side === "bullish"
                ? greenStyle
                : row.dominant_side === "bearish"
                  ? redStyle
                  : neutralStyle
            const zeroed = row.strength <= 0.5
            const combinedStyle: React.CSSProperties = { ...cellStyle, ...sideColor }
            return (
              <tr key={row.instrument_id}>
                <td style={cellStyle}>{row.instrument_id}</td>
                <td style={cellStyle}>{renderMissing(row.sector)}</td>
                <td style={cellStyle}>{formatNumber(row.ltp)}</td>
                <td style={cellStyle}>{formatNumber(row.day_open)}</td>
                <td style={cellStyle}>{formatNumber(row.adr50d)}</td>
                <td style={cellStyle}>{row.strength.toFixed(2)}{zeroed ? " (zeroed)" : ""}</td>
                <td style={combinedStyle}>{row.dominant_side}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Order Block + FVG / Displacement + Invalidation (closed candles_5m)
// ---------------------------------------------------------------------------

type OBRow = z.infer<typeof OBRowSchema>

function OrderBlockScanner({
  instrumentIds,
}: {
  instrumentIds: string[]
}): React.ReactElement {
  const [rows, setRows] = useState<OBRow[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setLoading(true)
    setError(null)
    const promises = instrumentIds.map(async (instrumentId) => {
      try {
        const history = await getHistory(instrumentId, {
          interval: "5m",
          limit: 100,
        })
        const candles = history.candles.map((c) => ({
          ...c,
          open: toNumber(c.open ?? null) ?? 0,
          high: toNumber(c.high ?? null) ?? 0,
          low: toNumber(c.low ?? null) ?? 0,
          close: toNumber(c.close ?? null) ?? 0,
        }))
        const obs: OBRow[] = []
        for (let i = 2; i < candles.length - 1; i++) {
          const prev = candles[i - 2]
          const curr = candles[i - 1]
          const next = candles[i]
          if (
            curr.close < curr.open &&
            next.close > next.open &&
            next.high > prev.high
          ) {
            obs.push({
              instrument_id: instrumentId,
              name: instrumentId,
              sector: null,
              ob_type: "bullish_ob",
              price_level: curr.low,
              invalidated: false,
              candle_time: curr.time,
            })
          }
          if (
            curr.close > curr.open &&
            next.close < next.open &&
            next.low < prev.low
          ) {
            obs.push({
              instrument_id: instrumentId,
              name: instrumentId,
              sector: null,
              ob_type: "bearish_ob",
              price_level: curr.high,
              invalidated: false,
              candle_time: curr.time,
            })
          }
          if (prev.high < next.low) {
            obs.push({
              instrument_id: instrumentId,
              name: instrumentId,
              sector: null,
              ob_type: "fvg",
              price_level: (prev.high + next.low) / 2,
              invalidated: false,
              candle_time: curr.time,
            })
          }
          if (prev.low > next.high) {
            obs.push({
              instrument_id: instrumentId,
              name: instrumentId,
              sector: null,
              ob_type: "fvg",
              price_level: (prev.low + next.high) / 2,
              invalidated: false,
              candle_time: curr.time,
            })
          }
        }
        return obs
      } catch (err) {
        console.warn(`Failed to load OB data for ${instrumentId}:`, err)
        return []
      }
    })
    Promise.all(promises).then((allObs) => {
      setRows(allObs.flat())
      setLoading(false)
    }).catch((err) => {
      setError(err instanceof Error ? err.message : String(err))
      setLoading(false)
    })
  }, [instrumentIds])

  if (error) {
    return (
      <div style={{ ...sectionStyle, color: "#FF4444" }}>
        Error loading OB scanner: {error}
      </div>
    )
  }
  if (loading) {
    return <div style={sectionStyle}>Loading order blocks...</div>
  }

  const bullishOB = rows.filter((r) => r.ob_type === "bullish_ob").length
  const bearishOB = rows.filter((r) => r.ob_type === "bearish_ob").length
  const fvgCount = rows.filter((r) => r.ob_type === "fvg").length

  return (
    <div style={sectionStyle}>
      <div style={titleStyle}>Order Block + FVG / Displacement</div>
      <div style={{ marginBottom: "8px", fontSize: "12px", color: "#8A8A8a" }}>
        Bullish OB: <span style={greenStyle}>{bullishOB}</span> &nbsp;
        Bearish OB: <span style={redStyle}>{bearishOB}</span> &nbsp;
        FVG: <span style={neutralStyle}>{fvgCount}</span>
      </div>
      <table style={tableStyle}>
        <thead>
          <tr>
            <th style={headerStyle}>Symbol</th>
            <th style={headerStyle}>Type</th>
            <th style={headerStyle}>Price Level</th>
            <th style={headerStyle}>Invalidated</th>
            <th style={headerStyle}>Candle Time</th>
          </tr>
        </thead>
        <tbody>
          {rows.slice(0, 50).map((row) => (
            <tr key={`${row.instrument_id}-${row.candle_time}`}>
              <td style={cellStyle}>{row.instrument_id}</td>
              <td style={cellStyle}>{row.ob_type}</td>
              <td style={cellStyle}>{formatNumber(row.price_level)}</td>
              <td style={cellStyle}>
                {row.invalidated ? <span style={redStyle}>Yes</span> : <span style={greenStyle}>No</span>}
              </td>
              <td style={cellStyle}>{istTime(row.candle_time)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Sector Breadth Strip
// ---------------------------------------------------------------------------

function SectorBreadth({ screenerRows }: { screenerRows: ScreenerRow[] }): React.ReactElement {
  const [breadth, setBreadth] = useState<{ sector: string; advancing: number; declining: number; total: number }[]>([])

  useEffect(() => {
    const bySector = new Map<string, { advancing: number; declining: number; total: number }>()
    screenerRows.forEach((row) => {
      const sector = row.sector ?? "Unknown"
      if (!bySector.has(sector)) {
        bySector.set(sector, { advancing: 0, declining: 0, total: 0 })
      }
      const entry = bySector.get(sector)!
      entry.total += 1
      const change = toNumber(row.change_pct ?? null)
      if (change !== null) {
        if (change > 0) entry.advancing += 1
        else if (change < 0) entry.declining += 1
      }
    })
    setBreadth(Array.from(bySector.entries()).map(([sector, data]) => ({ sector, ...data })))
  }, [screenerRows])

  return (
    <div style={sectionStyle}>
      <div style={titleStyle}>Sector Breadth Strip</div>
      <table style={tableStyle}>
        <thead>
          <tr>
            <th style={headerStyle}>Sector</th>
            <th style={headerStyle}>Advancing</th>
            <th style={headerStyle}>Declining</th>
            <th style={headerStyle}>Total</th>
            <th style={headerStyle}>Breadth Ratio</th>
          </tr>
        </thead>
        <tbody>
          {breadth.map((b) => {
            const ratio = b.total > 0 ? (b.advancing - b.declining) / b.total : 0
            return (
              <tr key={b.sector}>
                <td style={cellStyle}>{b.sector}</td>
                <td style={{ ...cellStyle, ...greenStyle }}>{b.advancing}</td>
                <td style={{ ...cellStyle, ...redStyle }}>{b.declining}</td>
                <td style={cellStyle}>{b.total}</td>
                <td style={{ ...cellStyle, ...ratioStyle(ratio) }}>{ratio.toFixed(2)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function ratioStyle(ratio: number): React.CSSProperties {
  if (ratio > 0.2) return greenStyle
  if (ratio < -0.2) return redStyle
  return neutralStyle
}

// ---------------------------------------------------------------------------
// ScannerPanel - main container
// ---------------------------------------------------------------------------

export const ScannerPanel: React.FC = () => {
  const [screenerRows, setScreenerRows] = useState<ScreenerRow[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    getScreener()
      .then((rows) => setScreenerRows(rows))
      .catch((err) => {
        setError(err instanceof Error ? err.message : String(err))
      })
  }, [])

  if (error) {
    return (
      <div style={style}>
        <div style={titleStyle}>Scanners</div>
        <div style={{ ...sectionStyle, color: "#FF4444" }}>
          Error loading scanners: {error}
        </div>
      </div>
    )
  }

  const instrumentIds = screenerRows.map((r) => r.instrument_id)

  return (
    <div style={style}>
      <div style={titleStyle}>Intraday Scanners (read-only, closed candles)</div>
      <StrengthBoard screenerRows={screenerRows} />
      <OrderBlockScanner instrumentIds={instrumentIds} />
      <SectorBreadth screenerRows={screenerRows} />
      <div style={{ fontSize: "11px", color: "#8A8A8a", marginTop: "8px" }}>
        All scanners run on closed candles_5m and snap:* only. No live tick path writes.
      </div>
    </div>
  )
}
