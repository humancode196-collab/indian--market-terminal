import { useEffect } from 'react'

import { selectQuote, useQuoteStore } from '../data/quoteStore'
import { marketWs } from '../data/wsClient'
import { formatInr, formatPct, toNumber } from '../lib/format'

export const INDEX_INSTRUMENTS = [
  { id: 'NSE:NIFTY50', label: 'NIFTY 50' },
  { id: 'BSE:SENSEX', label: 'SENSEX' },
  { id: 'NSE:BANKNIFTY', label: 'BANK NIFTY' },
] as const

function TickerItem({ id, label }: { id: string; label: string }) {
  const quote = useQuoteStore(selectQuote(id))
  const changePct = toNumber(quote?.change_pct ?? null)
  const tone =
    changePct === null || changePct === 0
      ? 'text-neutral-400'
      : changePct > 0
        ? 'text-emerald-400'
        : 'text-rose-400'
  return (
    <div className="flex items-center gap-2 whitespace-nowrap px-2 text-xs tabular-nums">
      <span className="text-neutral-500">{label}</span>
      <span className="text-neutral-100">{formatInr(quote?.ltp ?? null)}</span>
      <span className={tone}>{formatPct(quote?.change_pct ?? null)}</span>
    </div>
  )
}

export function TickerTape() {
  useEffect(() => {
    const releases = INDEX_INSTRUMENTS.map((index) =>
      marketWs.subscribe(index.id),
    )
    return () => {
      for (const release of releases) {
        release()
      }
    }
  }, [])

  return (
    <div className="flex h-6 items-center overflow-hidden border-b border-[#262626] bg-[#0d0d0d]">
      {INDEX_INSTRUMENTS.map((index) => (
        <TickerItem key={index.id} id={index.id} label={index.label} />
      ))}
    </div>
  )
}
