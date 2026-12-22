import { useVirtualizer } from '@tanstack/react-virtual'
import { useEffect, useRef, useState } from 'react'

import type { Quote } from '../../contracts/schema'
import { selectQuote, useQuoteStore } from '../../data/quoteStore'
import { searchInstruments, type Instrument } from '../../data/rest'
import { MAX_SUBSCRIPTIONS, marketWs } from '../../data/wsClient'
import {
  formatInr,
  formatPct,
  formatSigned,
  toNumber,
} from '../../lib/format'

type MonitorTab = 'gainers' | 'losers' | 'indices'
type SortMode = 'gainers' | 'losers'

const INDEX_ROWS = [
  { id: 'NSE:NIFTY50', label: 'NIFTY 50' },
  { id: 'BSE:SENSEX', label: 'SENSEX' },
  { id: 'NSE:BANKNIFTY', label: 'BANK NIFTY' },
] as const

// TickerTape holds 3 subscription slots on the shared socket.
const UNIVERSE_LIMIT = MAX_SUBSCRIPTIONS - INDEX_ROWS.length

const TABS: Array<{ id: MonitorTab; label: string }> = [
  { id: 'gainers', label: 'Gainers' },
  { id: 'losers', label: 'Losers' },
  { id: 'indices', label: 'Indices' },
]

function sortIds(
  instruments: Instrument[],
  quotes: Record<string, Quote>,
  mode: SortMode,
): string[] {
  return instruments
    .map((instrument) => ({
      id: instrument.instrument_id,
      pct: toNumber(quotes[instrument.instrument_id]?.change_pct ?? null),
    }))
    .sort((a, b) => {
      if (a.pct === null && b.pct === null) {
        return a.id.localeCompare(b.id)
      }
      if (a.pct === null) {
        return 1
      }
      if (b.pct === null) {
        return -1
      }
      return mode === 'gainers' ? b.pct - a.pct : a.pct - b.pct
    })
    .map((entry) => entry.id)
}

function MonitorRow({
  instrumentId,
  label,
}: {
  instrumentId: string
  label: string
}) {
  const quote = useQuoteStore(selectQuote(instrumentId))
  const rowRef = useRef<HTMLDivElement | null>(null)
  const prevLtp = useRef<number | null>(null)
  const ltp = toNumber(quote?.ltp ?? null)

  useEffect(() => {
    const el = rowRef.current
    if (el === null) {
      return
    }
    const previous = prevLtp.current
    prevLtp.current = ltp
    if (ltp === null || previous === null || ltp === previous) {
      return
    }
    const flashClass = ltp > previous ? 'tick-up' : 'tick-down'
    el.classList.remove('tick-up', 'tick-down')
    void el.offsetWidth
    el.classList.add(flashClass)
  }, [ltp])

  useEffect(() => {
    const el = rowRef.current
    if (el === null) {
      return
    }
    const clear = () => el.classList.remove('tick-up', 'tick-down')
    el.addEventListener('animationend', clear)
    return () => el.removeEventListener('animationend', clear)
  }, [])

  const changePct = toNumber(quote?.change_pct ?? null)
  const tone =
    changePct === null || changePct === 0
      ? 'text-neutral-400'
      : changePct > 0
        ? 'text-emerald-400'
        : 'text-rose-400'
  const arrow =
    changePct === null || changePct === 0 ? '' : changePct > 0 ? '▲ ' : '▼ '

  return (
    <div
      ref={rowRef}
      role="row"
      data-instrument={instrumentId}
      data-seq={quote?.seq ?? ''}
      data-received-ts={quote?.received_ts ?? ''}
      className="grid h-6 grid-cols-[1fr_5rem_5rem_5rem] items-center border-b border-[#1a1a1a] px-2 text-xs tabular-nums"
    >
      <span className="truncate text-neutral-200" title={instrumentId}>
        {label}
      </span>
      <span className="text-right text-neutral-100">
        {formatInr(quote?.ltp ?? null)}
      </span>
      <span className={`text-right ${tone}`}>
        {formatSigned(quote?.change ?? null)}
      </span>
      <span className={`text-right ${tone}`}>
        {arrow}
        {formatPct(quote?.change_pct ?? null)}
      </span>
    </div>
  )
}

export function WeiPanel() {
  const [tab, setTab] = useState<MonitorTab>('gainers')
  const [instruments, setInstruments] = useState<Instrument[]>([])
  const [rowIds, setRowIds] = useState<string[]>([])
  const [rowLabels, setRowLabels] = useState<Record<string, string>>({})
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>(
    'loading',
  )
  const scrollRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    let cancelled = false
    const releases: Array<() => void> = []
    searchInstruments('', UNIVERSE_LIMIT)
      .then((response) => {
        if (cancelled) {
          return
        }
        const labels: Record<string, string> = {}
        for (const instrument of response.items) {
          labels[instrument.instrument_id] =
            instrument.symbol || instrument.instrument_id
        }
        for (const index of INDEX_ROWS) {
          labels[index.id] = index.label
        }
        setInstruments(response.items)
        setRowLabels(labels)
        const ids = new Set<string>(response.items.map((i) => i.instrument_id))
        for (const index of INDEX_ROWS) {
          ids.add(index.id)
        }
        for (const id of ids) {
          releases.push(marketWs.subscribe(id))
        }
        setRowIds(sortIds(response.items, useQuoteStore.getState().quotes, 'gainers'))
        setStatus('ready')
      })
      .catch(() => {
        if (!cancelled) {
          setStatus('error')
        }
      })
    return () => {
      cancelled = true
      for (const release of releases) {
        release()
      }
    }
  }, [])

  useEffect(() => {
    if (tab === 'indices') {
      setRowIds(INDEX_ROWS.map((index) => index.id))
      return
    }
    if (instruments.length === 0) {
      return
    }
    const update = () => {
      setRowIds(sortIds(instruments, useQuoteStore.getState().quotes, tab))
    }
    update()
    const timer = window.setInterval(update, 1000)
    return () => window.clearInterval(timer)
  }, [instruments, tab])

  const virtualizer = useVirtualizer({
    count: rowIds.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 24,
    overscan: 10,
  })

  return (
    <div className="flex h-full flex-col bg-[#0A0A0A]">
      <div className="flex items-center gap-1 border-b border-[#262626] px-2 py-1 text-[10px] uppercase">
        {TABS.map((entry) => (
          <button
            key={entry.id}
            type="button"
            onClick={() => setTab(entry.id)}
            className={`px-2 py-0.5 ${
              tab === entry.id
                ? 'bg-[#FF9900]/20 text-[#FF9900]'
                : 'text-neutral-400 hover:text-neutral-200'
            }`}
          >
            {entry.label}
          </button>
        ))}
        <span className="ml-auto text-neutral-600">
          {status === 'ready' ? `${rowIds.length} rows` : status}
        </span>
      </div>
      <div className="grid grid-cols-[1fr_5rem_5rem_5rem] border-b border-[#262626] px-2 py-1 text-[10px] uppercase text-neutral-500">
        <span>Symbol</span>
        <span className="text-right">LTP</span>
        <span className="text-right">Chg</span>
        <span className="text-right">Chg %</span>
      </div>
      <div ref={scrollRef} className="min-h-0 flex-1 overflow-auto">
        <div
          className="relative w-full"
          style={{ height: `${virtualizer.getTotalSize()}px` }}
        >
          {virtualizer.getVirtualItems().map((virtualRow) => {
            const id = rowIds[virtualRow.index]
            if (id === undefined) {
              return null
            }
            return (
              <div
                key={id}
                className="absolute left-0 top-0 w-full"
                style={{
                  height: `${virtualRow.size}px`,
                  transform: `translateY(${virtualRow.start}px)`,
                }}
              >
                <MonitorRow
                  instrumentId={id}
                  label={rowLabels[id] ?? id}
                />
              </div>
            )
          })}
        </div>
        {status === 'ready' && rowIds.length === 0 && (
          <div className="p-4 text-xs text-neutral-500">
            No instruments available
          </div>
        )}
        {status === 'error' && (
          <div className="p-4 text-xs text-rose-400">
            Failed to load instruments
          </div>
        )}
      </div>
    </div>
  )
}
