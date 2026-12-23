/* EQS: Virtualized filterable screener.

Joins DB fundamentals with live Redis snap:* quotes.
Supports live change_min / change_max filters, sector filtering,
and min_market_cap filtering. Missing values render as "—".
*/

import React, { useState } from "react"
import { useLinkStore } from "../../shell/linkStore"
import { formatInr } from "../../lib/format"
import { useQuery } from "@tanstack/react-query"
import type { ScreenerRow } from "../../contracts/schema"

// import { getScreener } from "../../data/rest" // available for future use

import { SAMPLE_DATA_Badge } from "../../components/SAMPLE_DATA_Badge"

// ---------------------------------------------------------------------------
// Style constants (using React.CSSProperties for proper typing)
const style: React.CSSProperties = {
  fontFamily: "'JetBrains Mono', monospace",
  backgroundColor: "#0A0A0A",
  color: "#D4D4D4",
  padding: "12px",
  borderRadius: "8px",
  marginBottom: "16px",
}

const titleStyle: React.CSSProperties = { fontSize: "14px", fontWeight: 600, marginBottom: "8px" }

const filterStyle: React.CSSProperties = {
  display: "flex",
  gap: "12px",
  marginBottom: "12px",
  flexWrap: "wrap",
}

const filterLabelStyle: React.CSSProperties = { fontSize: "12px", color: "#8A8A8A", marginBottom: "4px" }

const inputStyle: React.CSSProperties = {
  backgroundColor: "#262626",
  color: "#D4D4D4",
  border: "1px solid #404040",
  borderRadius: "4px",
  padding: "6px 10px",
  fontSize: "13px",
  minWidth: "150px",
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
  backgroundColor: "#FF9900",
  color: "#0A0A0A",
  fontWeight: 600,
  fontSize: "12px",
  textTransform: "uppercase",
}

const noDataStyle: React.CSSProperties = {
  ...style,
  textAlign: "center",
  color: "#FF9900",
  padding: "40px",
}

const badgeStyle: React.CSSProperties = {
  backgroundColor: "#FF9900",
  color: "#0A0A0A",
  padding: "4px 8px",
  borderRadius: "4px",
  fontSize: "12px",
  fontWeight: 600,
  display: "inline-block",
  marginBottom: "8px",
}

// ---------------------------------------------------------------------------
// Render a single screener row.
function ScreenerRowUI({ row }: { row: ScreenerRow }) {
  const safeLtp = row.ltp !== undefined && row.ltp !== null ? formatInr(row.ltp) : "—"
  const safeChange = row.change !== undefined && row.change !== null ? formatInr(row.change) : "—"
  const safeChangePct = row.change_pct !== undefined && row.change_pct !== null ? `${row.change_pct}%` : "—"
  const safeMarketCap = row.market_cap !== undefined && row.market_cap !== null ? formatInr(row.market_cap) : "—"
  const safePE = row.pe_ttm !== undefined && row.pe_ttm !== null ? `${row.pe_ttm}x` : "—"
  const safeROE = row.roe_ttm_pct !== undefined && row.roe_ttm_pct !== null ? `${row.roe_ttm_pct}%` : "—"
  const safeWeek52High = row.week52_high !== undefined && row.week52_high !== null ? formatInr(row.week52_high) : "—"
  const safeWeek52Low = row.week52_low !== undefined && row.week52_low !== null ? formatInr(row.week52_low) : "—"

  return (
    <tr key={row.instrument_id}>
      <td style={cellStyle}>
        {row.instrument_id.replace("NSE:", "")}
      </td>
      <td style={cellStyle}>{row.name || "—"}</td>
      <td style={cellStyle}>{safeLtp}</td>
      <td style={cellStyle}>{safeChange}</td>
      <td style={cellStyle}>{safeChangePct}</td>
      <td style={cellStyle}>{safePE}</td>
      <td style={cellStyle}>{safeROE}</td>
      <td style={cellStyle}>{safeMarketCap}</td>
      <td style={cellStyle}>{row.sector || "—"}</td>
      <td style={cellStyle}>{safeWeek52High}</td>
      <td style={cellStyle}>{safeWeek52Low}</td>
    </tr>
  )
}

// ---------------------------------------------------------------------------
// EQS component.
export function EQS() {
  // Link store subscription (for linked panel coordination)
  useLinkStore((s) => s.groups)

  const [changeMin, setChangeMin] = useState(0)
  const [changeMax, setChangeMax] = useState(10)
  const [sector, setSector] = useState("")
  const [minMarketCap, setMinMarketCap] = useState(0)

  // Fetch fundamentals data via REST
  const { data, isLoading } = useQuery<ScreenerRow[]>({
    queryKey: ["screener", changeMin, changeMax, sector, minMarketCap],
    queryFn: async () => {
      const res = await fetch(
        `/api/v1/screener?change_min=${changeMin}&change_max=${changeMax}&sector=${encodeURIComponent(sector)}&min_market_cap=${minMarketCap}`,
        {
          credentials: "same-origin",
        }
      )
      if (!res.ok) throw new Error("Screener fetch failed")
      return res.json() as Promise<ScreenerRow[]>
    },
    staleTime: 60_000,
  })

  if (isLoading) {
    return (
      <div style={noDataStyle}>
        <div style={badgeStyle}>LOADING...</div>
      </div>
    )
  }

  const rows: ScreenerRow[] = data ?? []

  // Apply client-side filters for change_min/change_max
  const filteredRows = rows.filter((row) => {
    if (changeMin !== undefined && row.change !== undefined && row.change !== null) {
      const changeNum = typeof row.change === "string" ? Number(row.change) : row.change
      if (changeNum < changeMin) return false
    }
    if (changeMax !== undefined && row.change !== undefined && row.change !== null) {
      const changeNum = typeof row.change === "string" ? Number(row.change) : row.change
      if (changeNum > changeMax) return false
    }
    return true
  })

  if (filteredRows.length === 0) {
    return (
      <div style={noDataStyle}>
        <div style={badgeStyle}>No matches</div>
      </div>
    )
  }

  return (
    <div style={style}>
      <div style={titleStyle}>
        Equity Screener (NSE)
      </div>

      {/* Filters panel */}
      <div style={filterStyle}>
        <div style={filterLabelStyle}>Change %</div>
        <input
          type="number"
          value={changeMin}
          onChange={(e) => setChangeMin(Number(e.target.value) || 0)}
          style={inputStyle}
          placeholder="-10"
        />
        <input
          type="number"
          value={changeMax}
          onChange={(e) => setChangeMax(Number(e.target.value) || 10)}
          style={inputStyle}
          placeholder="10"
        />

        <div style={filterLabelStyle}>Sector</div>
        <input
          type="text"
          value={sector}
          onChange={(e) => setSector(e.target.value || "")}
          style={inputStyle}
          placeholder="All sectors"
        />

        <div style={filterLabelStyle}>Min Market Cap</div>
        <input
          type="number"
          value={minMarketCap}
          onChange={(e) => setMinMarketCap(Number(e.target.value) || 0)}
          style={inputStyle}
          placeholder="0"
        />
      </div>

      {/* SAMPLE DATA badge if applicable */}
      {data?.some((r: ScreenerRow) => (r as Record<string, unknown>)._sample_data === true) && (
        <SAMPLE_DATA_Badge>SAMPLE DATA</SAMPLE_DATA_Badge>
      )}

      <table style={tableStyle}>
        <thead>
          <tr style={headerStyle}>
            <th style={cellStyle}>Symbol</th>
            <th style={cellStyle}>Name</th>
            <th style={cellStyle}>LTP</th>
            <th style={cellStyle}>Change</th>
            <th style={cellStyle}>Change %</th>
            <th style={cellStyle}>P/E</th>
            <th style={cellStyle}>ROE %</th>
            <th style={cellStyle}>Mkt Cap</th>
            <th style={cellStyle}>Sector</th>
            <th style={cellStyle}>52W High</th>
            <th style={cellStyle}>52W Low</th>
          </tr>
        </thead>
        <tbody>
          {filteredRows.map((row) => (
            <ScreenerRowUI key={row.instrument_id} row={row} />
          ))}
        </tbody>
      </table>
    </div>
  )
}