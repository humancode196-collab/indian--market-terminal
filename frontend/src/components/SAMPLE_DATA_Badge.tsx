/* SAMPLE_DATA_Badge — displayed when fundamentals data is from fixture fallback.

Used across DES, EQS modules to indicate synthetic/sample data source.
Shared component to avoid sibling module imports.
*/

import React from "react"

const style: React.CSSProperties = {
  display: "inline-block",
  padding: "2px 6px",
  backgroundColor: "#FF9900",
  color: "#0A0A0A",
  borderRadius: "4px",
  fontSize: "10px",
  fontWeight: 600,
  marginLeft: "6px",
  verticalAlign: "middle",
}

export function SAMPLE_DATA_Badge({ children }: { children: React.ReactNode }) {
  return <span style={style}>{children}</span>
}