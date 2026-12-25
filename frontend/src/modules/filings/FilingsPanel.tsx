/* FilingsPanel - read-only NSE press releases and circulars.

Fetches news/filings synced by the off-hours EOD sync pipeline
(backend/scripts/eod_sync: run-filings). Read-only: never writes to live
storage or the tick path.

Rules (frontend/AGENTS.md):
  - TS 6.0: no `any`, no `baseUrl`.
  - Zod validation for all API responses.
  - Missing values render as "—".
  - Modules never import sibling modules.
*/

import React, { useCallback, useEffect, useState } from 'react'
import { z } from 'zod'
import { getFilings } from '../../data/rest'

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

const neutralStyle: React.CSSProperties = { color: "#8A8A8a" }

// ---------------------------------------------------------------------------
// Zod schema (validate API response items)
// ---------------------------------------------------------------------------

const FilingsItemSchema = z.object({
  headline: z.string(),
  content_type: z.string().nullable(),
  link: z.string().nullable(),
  source: z.string(),
  published_date: z.string(),
  category: z.string().nullable(),
})

type FilingsRow = z.infer<typeof FilingsItemSchema>

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function renderMissing(value: string | null | undefined): React.ReactNode {
  if (value === null || value === undefined) {
    return <span style={neutralStyle}>—</span>
  }
  return value
}

function istDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata" })
}

// ---------------------------------------------------------------------------
// FilingsPanel
// ---------------------------------------------------------------------------

export const FilingsPanel: React.FC = () => {
  const [rows, setRows] = useState<FilingsRow[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const loadFilings = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const items = await getFilings({ limit: 100 })
      setRows(items)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    loadFilings()
  }, [loadFilings])

  if (error) {
    return (
      <div style={style}>
        <div style={titleStyle}>News & Filings</div>
        <div style={{ ...sectionStyle, color: "#FF4444" }}>
          Error loading filings: {error}
        </div>
      </div>
    )
  }

  return (
    <div style={style}>
      <div style={titleStyle}>News & Filings</div>
      {loading && <div style={sectionStyle}>Loading filings...</div>}
      {!loading && rows.length === 0 && (
        <div style={sectionStyle}>No filings available.</div>
      )}
      {!loading && rows.length > 0 && (
        <table style={tableStyle}>
          <thead>
            <tr>
              <th style={headerStyle}>Date</th>
              <th style={headerStyle}>Source</th>
              <th style={headerStyle}>Category</th>
              <th style={headerStyle}>Headline</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={`${row.source}-${row.published_date}-${row.headline}`}>
                <td style={cellStyle}>{istDate(row.published_date)}</td>
                <td style={cellStyle}>{renderMissing(row.source)}</td>
                <td style={cellStyle}>{renderMissing(row.category)}</td>
                <td style={cellStyle}>
                  {row.link ? (
                    <a
                      href={row.link}
                      target="_blank"
                      rel="noopener noreferrer"
                      style={{ ...cellStyle, color: "#00FF88", textDecoration: "none" }}
                    >
                      {renderMissing(row.headline)}
                    </a>
                  ) : (
                    renderMissing(row.headline)
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div style={{ fontSize: "11px", color: "#8A8A8a", marginTop: "8px" }}>
        Read-only: synced by off-hours EOD pipeline (press releases +
        circulars). No live tick path writes.
      </div>
    </div>
  )
}
