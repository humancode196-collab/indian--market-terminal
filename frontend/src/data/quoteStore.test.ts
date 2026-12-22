import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import type { Quote } from '../contracts/schema'
import {
  STALE_AFTER_MS,
  isStale,
  selectLtp,
  selectQuote,
  useQuoteStore,
} from './quoteStore'

function makeQuote(seq: number, ltp = '100'): Quote {
  return {
    instrument_id: 'NSE:M&M',
    ltp,
    prev_close: null,
    cum_volume: null,
    exchange_ts: '2026-12-22T04:30:00Z',
    received_ts: '2026-12-22T04:30:00Z',
    seq,
    change: null,
    change_pct: null,
    day_open: null,
    day_high: null,
    day_low: null,
  }
}

describe('quoteStore', () => {
  beforeEach(() => {
    useQuoteStore.getState().reset()
  })

  afterEach(() => {
    useQuoteStore.getState().reset()
  })

  it('drops non-newer quote seq values', () => {
    const store = useQuoteStore.getState()
    expect(store.applyQuote(makeQuote(5, '100'))).toBe(true)
    expect(store.applyQuote(makeQuote(5, '101'))).toBe(false)
    expect(store.applyQuote(makeQuote(4, '99'))).toBe(false)
    expect(useQuoteStore.getState().quotes['NSE:M&M']?.ltp).toBe('100')
    expect(store.applyQuote(makeQuote(6, '102'))).toBe(true)
    expect(useQuoteStore.getState().quotes['NSE:M&M']?.ltp).toBe('102')
  })

  it('accepts snapshots even when seq is lower', () => {
    const store = useQuoteStore.getState()
    store.applyQuote(makeQuote(10, '110'))
    store.applySnapshot(makeQuote(3, '103'))
    expect(useQuoteStore.getState().quotes['NSE:M&M']?.seq).toBe(3)
    expect(useQuoteStore.getState().quotes['NSE:M&M']?.ltp).toBe('103')
  })

  it('exposes per-instrument selectors without touching other quotes', () => {
    const other: Quote = { ...makeQuote(1, '50'), instrument_id: 'NSE:INFY' }
    useQuoteStore.getState().applyQuote(makeQuote(2, '100'))
    useQuoteStore.getState().applyQuote(other)
    const state = useQuoteStore.getState()
    expect(selectQuote('NSE:M&M')(state)?.ltp).toBe('100')
    expect(selectLtp('NSE:INFY')(state)).toBe('50')
    expect(selectQuote('NSE:MISSING')(state)).toBeUndefined()
  })

  it('flags stale after 15s without a heartbeat', () => {
    expect(STALE_AFTER_MS).toBe(15_000)
    expect(isStale(null, 100_000)).toBe(false)
    expect(isStale(100_000, 100_000)).toBe(false)
    expect(isStale(100_000, 115_000)).toBe(false)
    expect(isStale(100_000, 115_001)).toBe(true)
  })

  it('tracks connection, heartbeat, and wake epoch', () => {
    const store = useQuoteStore.getState()
    store.setConnection('open')
    store.markHeartbeat(1234)
    store.bumpWakeEpoch()
    store.bumpWakeEpoch()
    const state = useQuoteStore.getState()
    expect(state.connection).toBe('open')
    expect(state.lastHeartbeatAt).toBe(1234)
    expect(state.wakeEpoch).toBe(2)
    state.reset()
    expect(useQuoteStore.getState().connection).toBe('idle')
    expect(useQuoteStore.getState().quotes).toEqual({})
    expect(useQuoteStore.getState().lastHeartbeatAt).toBeNull()
  })
})
