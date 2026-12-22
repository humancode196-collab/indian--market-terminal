/* DES: Company profile + 8Q financials table + SAMPLE DATA badge.

Displays real synced fundamentals with fixture fallback.
Missing values render as "—" (EN-dash). Consolidated/standalone
separation shown with badges. SAMPLE DATA badge visible when using
fixture fallback instead of synced EOD data.
*/

import React, { useEffect, useState } from "react"
import { useLinkStore } from "../../shell/linkStore"
import { formatInr } from "../../lib/format"
import type { Fundamentals, StatementPeriod } from "../../contracts/schema"
import { getFundamentals } from "../../data/rest"

/* -- CSS -- */
const style: React.CSSProperties = {
  fontFamily: "'JetBrains Mono', monospace",
  backgroundColor: "#0A0A0A",
  color: "#D4D4D4",
  padding: "12px",
  borderRadius: "8px",
  marginBottom: "16px",
}

const titleStyle: React.CSSProperties = { fontSize: "14px", fontWeight: 600, marginBottom: "8px" }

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

const badgeStyle: React.CSSProperties = {
  display: "inline-block",
  padding: "2px 6px",
  backgroundColor: "#FF9900",
  color: "#0A0A0A",
  borderRadius: "4px",
  fontSize: "10px",
  fontWeight: 600,
  marginLeft: "6px",
}

/** Render a single 8Q period row. */
function PeriodRow({ period, basis, audited, revenue, operatingProfit, netProfit,
  dilutedEps, totalEquity, totalDebt }: {
  period: { period_end: string; period_type: string; basis: string; audited?: boolean | null }
  basis: string
  audited?: boolean | null
  revenue: number | null | undefined
  operatingProfit: number | null | undefined
  netProfit: number | null | undefined
  dilutedEps: number | null | undefined
  totalEquity: number | null | undefined
  totalDebt: number | null | undefined
}) {
  const safe = (v: number | null | undefined) =>
    v !== null && v !== undefined ? formatInr(v) : "—"

  return (
    <tr key={period.period_end}>
      <td style={cellStyle}>
        {period.period_end.split("-")[0]} Q{"Y"[period.period_type === "year" ? 1 : 0]}
      </td>
      <td style={cellStyle}>{basis}</td>
      <td style={cellStyle}>{audited ? "Yes" : "—"}</td>
      <td style={cellStyle}>{safe(revenue)}</td>
      <td style={cellStyle}>{safe(operatingProfit)}</td>
      <td style={cellStyle}>{safe(netProfit)}</td>
      <td style={cellStyle}>{safe(dilutedEps)}</td>
      <td style={cellStyle}>{safe(totalEquity)}</td>
      <td style={cellStyle}>{safe(totalDebt)}</td>
    </tr>
  )
}

/** DES component. */
export function DES() {
  const [data, setData] = useState<Fundamentals | null>(null)
  const [fromSample, setFromSample] = useState(false)
  const instrumentId = useLinkStore((s) => s.groups?.instrument_id || "NSE:TCS")

  useEffect(() => {
    async function load() {
      try {
        const result = await getFundamentals(instrumentId)
        setData(result)

        // Check if data came from sample/fixture source
        if (result?.synthetic === true || (result as Record<string, unknown>)?._sample_data === true) {
          setFromSample(true)
        } else {
          setFromSample(false)
        }
      } catch (e) {
        console.error("DES fundamentals load error:", e)
      }
    }
    load()
  }, [instrumentId])

  if (!data) {
    return (
      <div style={{ ...style, textAlign: "center", color: "#FF9900" }}>
        <div style={badgeStyle}>LOADING...</div>
      </div>
    )
  }

  const hasSampleBadge = fromSample || data?.synthetic === true

  return (
    <div style={style}>
      <div style={titleStyle}>
        {data.name} ({data.instrument_id})
      </div>

      {/* SAMPLE DATA badge */}
      {hasSampleBadge && (
        <div style={badgeStyle}>SAMPLE DATA</div>
      )}

      {/* Company description */}
      <div style={{ color: "#8A8A8A", fontSize: "12px", marginBottom: "12px" }}>
        {data.description || "—"}
      </div>

      {/* 8Q Financials Table */}
      <table style={tableStyle}>
        <thead>
          <tr style={headerStyle}>
            <th style={cellStyle}>Period</th>
            <th style={cellStyle}>Basis</th>
            <th style={cellStyle}>Audited</th>
            <th style={cellStyle}>Revenue</th>
            <th style={cellStyle}>Operating Profit</th>
            <th style={cellStyle}>Net Profit</th>
            <th style={cellStyle}>Diluted EPS</th>
            <th style={cellStyle}>Total Equity</th>
            <th style={cellStyle}>Total Debt</th>
          </tr>
        </thead>
        <tbody>
          {data.periods?.map((p: StatementPeriod) => (
            <PeriodRow
              key={p.period_end}
              period={p}
              basis={p.basis}
              audited={p.audited === true}
              revenue={typeof p.revenue === "number" ? p.revenue : undefined}
              operatingProfit={typeof p.operating_profit === "number" ? p.operating_profit : undefined}
              netProfit={typeof p.net_profit === "number" ? p.net_profit : undefined}
              dilutedEps={typeof p.diluted_eps === "number" ? p.diluted_eps : undefined}
              totalEquity={typeof p.total_equity === "number" ? p.total_equity : undefined}
              totalDebt={typeof p.total_debt === "number" ? p.total_debt : undefined}
            />
          ))}
        </tbody>
      </table>
    </div>
  )
}