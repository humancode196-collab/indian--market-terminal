import { create } from 'zustand'

import type { Quote } from '../contracts/schema'

export type ConnectionState =
  | 'idle'
  | 'connecting'
  | 'open'
  | 'reconnecting'
  | 'closed'

export const STALE_AFTER_MS = 15_000
export const HEARTBEAT_INTERVAL_MS = 5_000

export interface QuoteStoreState {
  quotes: Record<string, Quote>
  connection: ConnectionState
  lastHeartbeatAt: number | null
  wakeEpoch: number
  applySnapshot: (quote: Quote) => void
  applyQuote: (quote: Quote) => boolean
  setConnection: (connection: ConnectionState) => void
  markHeartbeat: (at: number) => void
  bumpWakeEpoch: () => void
  reset: () => void
}

const initialState = {
  quotes: {} as Record<string, Quote>,
  connection: 'idle' as ConnectionState,
  lastHeartbeatAt: null as number | null,
  wakeEpoch: 0,
}

export const useQuoteStore = create<QuoteStoreState>()((set, get) => ({
  ...initialState,
  applySnapshot: (quote) => {
    set((state) => ({
      quotes: { ...state.quotes, [quote.instrument_id]: quote },
    }))
  },
  applyQuote: (quote) => {
    const existing = get().quotes[quote.instrument_id]
    if (existing !== undefined && quote.seq <= existing.seq) {
      return false
    }
    set((state) => ({
      quotes: { ...state.quotes, [quote.instrument_id]: quote },
    }))
    return true
  },
  setConnection: (connection) => {
    set({ connection })
  },
  markHeartbeat: (at) => {
    set({ lastHeartbeatAt: at })
  },
  bumpWakeEpoch: () => {
    set((state) => ({ wakeEpoch: state.wakeEpoch + 1 }))
  },
  reset: () => {
    set({ ...initialState, quotes: {} })
  },
}))

export const selectQuote =
  (instrumentId: string) =>
  (state: QuoteStoreState): Quote | undefined =>
    state.quotes[instrumentId]

export const selectLtp =
  (instrumentId: string) =>
  (state: QuoteStoreState): Quote['ltp'] | undefined =>
    state.quotes[instrumentId]?.ltp

export function isStale(
  lastHeartbeatAt: number | null,
  now: number = Date.now(),
): boolean {
  if (lastHeartbeatAt === null) {
    return false
  }
  return now - lastHeartbeatAt > STALE_AFTER_MS
}
