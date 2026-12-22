import { useEffect, useRef, useState } from 'react'

import { selectQuote, useQuoteStore } from '../../data/quoteStore'
import {
  RestError,
  addWatchlistItem,
  createWatchlist,
  deleteWatchlist,
  listWatchlists,
  removeWatchlistItem,
  renameWatchlist,
  searchInstruments,
  type Instrument,
  type Watchlist,
  type WatchlistItem,
} from '../../data/rest'
import { marketWs } from '../../data/wsClient'
import {
  formatInr,
  formatPct,
  formatSigned,
  toNumber,
} from '../../lib/format'

interface WatchlistPanelProps {
  initialInstrumentId?: string | null
}

function errorMessage(error: unknown): string {
  if (error instanceof RestError) {
    return error.message
  }
  return 'request_failed'
}

function mergeItem(
  items: WatchlistItem[] | undefined,
  item: WatchlistItem,
): WatchlistItem[] {
  const current = items ?? []
  if (current.some((entry) => entry.instrument_id === item.instrument_id)) {
    return current
  }
  return [...current, item]
}

function WatchlistRow({
  instrumentId,
  onRemove,
  onAdd,
}: {
  instrumentId: string
  onRemove?: () => void
  onAdd?: () => void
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
      className="grid h-6 grid-cols-[1fr_5rem_5rem_4.5rem_1.5rem] items-center border-b border-[#1a1a1a] px-2 text-xs tabular-nums"
    >
      <span className="truncate text-neutral-200" title={instrumentId}>
        {instrumentId}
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
      {onRemove !== undefined && (
        <button
          type="button"
          onClick={onRemove}
          aria-label={`Remove ${instrumentId}`}
          className="text-right text-neutral-600 hover:text-rose-400"
        >
          ×
        </button>
      )}
      {onAdd !== undefined && (
        <button
          type="button"
          onClick={onAdd}
          aria-label={`Add ${instrumentId}`}
          className="text-right text-[#FF9900] hover:text-amber-300"
        >
          +
        </button>
      )}
    </div>
  )
}

export function WatchlistPanel({
  initialInstrumentId = null,
}: WatchlistPanelProps) {
  const [watchlists, setWatchlists] = useState<Watchlist[]>([])
  const [activeId, setActiveId] = useState<number | null>(null)
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>(
    'loading',
  )
  const [error, setError] = useState<string | null>(null)
  const [newName, setNewName] = useState('')
  const [renameValue, setRenameValue] = useState('')
  const [addQuery, setAddQuery] = useState('')
  const [results, setResults] = useState<Instrument[]>([])

  useEffect(() => {
    let cancelled = false
    listWatchlists()
      .then((lists) => {
        if (cancelled) {
          return
        }
        setWatchlists(lists)
        setActiveId(lists[0]?.id ?? null)
        setStatus('ready')
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setStatus('error')
          setError(errorMessage(err))
        }
      })
    return () => {
      cancelled = true
    }
  }, [])

  const active = watchlists.find((entry) => entry.id === activeId) ?? null
  const activeName = active?.name ?? ''
  const itemIds = (active?.items ?? []).map((item) => item.instrument_id)
  const itemKey = itemIds.join('|')

  useEffect(() => {
    setRenameValue(activeName)
  }, [activeId, activeName])

  useEffect(() => {
    const ids = new Set<string>(itemKey.length > 0 ? itemKey.split('|') : [])
    if (initialInstrumentId !== null) {
      ids.add(initialInstrumentId)
    }
    const releases = Array.from(ids, (id) => marketWs.subscribe(id))
    return () => {
      for (const release of releases) {
        release()
      }
    }
  }, [itemKey, initialInstrumentId])

  useEffect(() => {
    const query = addQuery.trim()
    if (query.length === 0) {
      setResults([])
      return
    }
    let cancelled = false
    const timer = window.setTimeout(() => {
      searchInstruments(query, 8)
        .then((response) => {
          if (!cancelled) {
            setResults(response.items)
          }
        })
        .catch(() => {
          if (!cancelled) {
            setResults([])
          }
        })
    }, 150)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [addQuery])

  const run = async <T,>(action: () => Promise<T>): Promise<T | null> => {
    try {
      setError(null)
      return await action()
    } catch (err: unknown) {
      setError(errorMessage(err))
      return null
    }
  }

  const handleCreate = async () => {
    const name = newName.trim()
    if (name.length === 0) {
      setError('name_required')
      return
    }
    const created = await run(() => createWatchlist(name))
    if (created === null) {
      return
    }
    setWatchlists((current) => [...current, created])
    setActiveId(created.id ?? activeId)
    setNewName('')
  }

  const handleRename = async () => {
    if (activeId === null) {
      return
    }
    const name = renameValue.trim()
    if (name.length === 0) {
      setError('name_required')
      return
    }
    const updated = await run(() => renameWatchlist(activeId, name))
    if (updated === null) {
      return
    }
    setWatchlists((current) =>
      current.map((entry) => (entry.id === activeId ? updated : entry)),
    )
  }

  const handleDelete = async () => {
    if (activeId === null) {
      return
    }
    const targetId = activeId
    const removed = await run(async () => {
      await deleteWatchlist(targetId)
      return true
    })
    if (removed === null) {
      return
    }
    setWatchlists((current) => {
      const next = current.filter((entry) => entry.id !== targetId)
      setActiveId(next[0]?.id ?? null)
      return next
    })
  }

  const handleAdd = async (instrumentId: string) => {
    if (activeId === null) {
      return
    }
    const item = await run(() => addWatchlistItem(activeId, instrumentId))
    if (item === null) {
      return
    }
    setWatchlists((current) =>
      current.map((entry) =>
        entry.id === activeId
          ? { ...entry, items: mergeItem(entry.items, item) }
          : entry,
      ),
    )
    setAddQuery('')
    setResults([])
  }

  const handleRemove = async (instrumentId: string) => {
    if (activeId === null) {
      return
    }
    const removed = await run(async () => {
      await removeWatchlistItem(activeId, instrumentId)
      return true
    })
    if (removed === null) {
      return
    }
    setWatchlists((current) =>
      current.map((entry) =>
        entry.id === activeId
          ? {
              ...entry,
              items: (entry.items ?? []).filter(
                (item) => item.instrument_id !== instrumentId,
              ),
            }
          : entry,
      ),
    )
  }

  return (
    <div className="flex h-full flex-col bg-[#0A0A0A]">
      <div className="flex flex-wrap items-center gap-1 border-b border-[#262626] px-2 py-1 text-[10px] uppercase">
        <select
          aria-label="Watchlist"
          value={activeId ?? ''}
          onChange={(event) => {
            const next = Number(event.target.value)
            setActiveId(Number.isNaN(next) ? null : next)
          }}
          className="border border-[#262626] bg-[#111111] px-1 py-0.5 text-xs text-neutral-200"
        >
          {watchlists.length === 0 && <option value="">No watchlists</option>}
          {watchlists.map((entry) => (
            <option key={entry.id ?? entry.name} value={entry.id ?? ''}>
              {entry.name}
            </option>
          ))}
        </select>
        <input
          value={newName}
          onChange={(event) => setNewName(event.target.value)}
          placeholder="New watchlist"
          aria-label="New watchlist name"
          className="w-28 border border-[#262626] bg-[#111111] px-1 py-0.5 text-xs text-neutral-200 outline-none placeholder:text-neutral-600"
        />
        <button
          type="button"
          onClick={() => void handleCreate()}
          className="border border-[#262626] px-1.5 py-0.5 text-neutral-300 hover:border-[#FF9900] hover:text-[#FF9900]"
        >
          Create
        </button>
        {initialInstrumentId !== null && (
          <span className="ml-auto text-neutral-600">
            Focus {initialInstrumentId}
          </span>
        )}
      </div>

      {active !== null && (
        <div className="flex flex-wrap items-center gap-1 border-b border-[#262626] px-2 py-1 text-[10px] uppercase">
          <input
            value={renameValue}
            onChange={(event) => setRenameValue(event.target.value)}
            aria-label="Rename watchlist"
            className="w-36 border border-[#262626] bg-[#111111] px-1 py-0.5 text-xs text-neutral-200 outline-none"
          />
          <button
            type="button"
            onClick={() => void handleRename()}
            className="border border-[#262626] px-1.5 py-0.5 text-neutral-300 hover:text-[#FF9900]"
          >
            Rename
          </button>
          <button
            type="button"
            onClick={() => void handleDelete()}
            className="border border-[#262626] px-1.5 py-0.5 text-neutral-300 hover:border-rose-500 hover:text-rose-400"
          >
            Delete
          </button>
        </div>
      )}

      {error !== null && (
        <div className="border-b border-[#262626] px-2 py-1 text-xs text-rose-400">
          {error}
        </div>
      )}

      {active !== null && (
        <>
          {initialInstrumentId !== null &&
            !itemIds.includes(initialInstrumentId) && (
              <div className="border-b border-[#262626] bg-[#0d0d0d]">
                <div className="flex items-center justify-between px-2 py-0.5 text-[10px] uppercase text-[#FF9900]">
                  <span>Focused from GO</span>
                  <span className="text-neutral-600">Press + to add</span>
                </div>
                <WatchlistRow
                  instrumentId={initialInstrumentId}
                  onAdd={() => void handleAdd(initialInstrumentId)}
                />
              </div>
            )}
          <div className="relative flex items-center gap-1 border-b border-[#262626] px-2 py-1">
            <input
              value={addQuery}
              onChange={(event) => setAddQuery(event.target.value)}
              placeholder="Add instrument (e.g. RELIANCE)"
              aria-label="Add instrument search"
              className="w-full border border-[#262626] bg-[#111111] px-1 py-0.5 text-xs text-neutral-200 outline-none placeholder:text-neutral-600"
            />
            {results.length > 0 && (
              <ul className="absolute left-2 top-full z-20 max-h-48 w-64 overflow-auto border border-[#262626] bg-[#111111] text-xs">
                {results.map((instrument) => (
                  <li key={instrument.instrument_id}>
                    <button
                      type="button"
                      onClick={() => void handleAdd(instrument.instrument_id)}
                      className="flex w-full items-center justify-between px-2 py-1 text-left text-neutral-300 hover:bg-neutral-800"
                    >
                      <span className="font-mono">
                        {instrument.instrument_id}
                      </span>
                      <span className="truncate pl-2 text-neutral-500">
                        {instrument.symbol}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="grid grid-cols-[1fr_5rem_5rem_4.5rem_1.5rem] border-b border-[#262626] px-2 py-1 text-[10px] uppercase text-neutral-500">
            <span>Instrument</span>
            <span className="text-right">LTP</span>
            <span className="text-right">Chg</span>
            <span className="text-right">Chg %</span>
            <span />
          </div>
          <div className="min-h-0 flex-1 overflow-auto">
            {itemIds.length === 0 && (
              <div className="p-3 text-xs text-neutral-500">
                No instruments in this watchlist
              </div>
            )}
            {itemIds.map((instrumentId) => (
              <WatchlistRow
                key={instrumentId}
                instrumentId={instrumentId}
                onRemove={() => void handleRemove(instrumentId)}
              />
            ))}
          </div>
        </>
      )}

      {active === null && status === 'ready' && (
        <div className="p-3 text-xs text-neutral-500">
          Create a watchlist to start tracking instruments
        </div>
      )}
      {status === 'loading' && (
        <div className="p-3 text-xs text-neutral-500">Loading watchlists</div>
      )}
      {status === 'error' && error === null && (
        <div className="p-3 text-xs text-rose-400">
          Failed to load watchlists
        </div>
      )}
    </div>
  )
}
