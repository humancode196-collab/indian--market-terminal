import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useQuoteStore } from './quoteStore'
import {
  BASE_BACKOFF_MS,
  MAX_SUBSCRIPTIONS,
  MarketWsClient,
  type SocketLike,
  type VisibilitySource,
} from './wsClient'

const INST = 'NSE:M&M'

class FakeSocket implements SocketLike {
  readyState = 0
  sent: string[] = []
  closedWith: Array<{ code?: number; reason?: string }> = []
  onopen: (() => void) | null = null
  onmessage: ((data: string) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null

  send(data: string): void {
    this.sent.push(data)
  }

  close(code?: number, reason?: string): void {
    this.closedWith.push({ code, reason })
    this.readyState = 3
    this.onclose?.()
  }

  open(): void {
    this.readyState = 1
    this.onopen?.()
  }

  serverClose(): void {
    this.readyState = 3
    this.onclose?.()
  }

  deliver(frame: unknown): void {
    this.onmessage?.(typeof frame === 'string' ? frame : JSON.stringify(frame))
  }

  subscribeFrames(): Array<{ v: number; type: string; instrument_id: string }> {
    return this.sent.map(
      (raw) =>
        JSON.parse(raw) as { v: number; type: string; instrument_id: string },
    )
  }
}

class FakeVisibility implements VisibilitySource {
  visibilityState = 'hidden'
  private readonly listeners = new Set<() => void>()

  addEventListener(_type: 'visibilitychange', listener: () => void): void {
    this.listeners.add(listener)
  }

  removeEventListener(_type: 'visibilitychange', listener: () => void): void {
    this.listeners.delete(listener)
  }

  emit(state: string): void {
    this.visibilityState = state
    for (const listener of this.listeners) {
      listener()
    }
  }
}

function envelope(type: 'quote' | 'snapshot', seq: number, ltp = '100') {
  return {
    v: 1,
    type,
    instrument_id: INST,
    payload: {
      instrument_id: INST,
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
    },
    ts: '2026-12-22T04:30:00Z',
  }
}

function setup(options: {
  random?: () => number
  documentRef?: VisibilitySource | null
} = {}) {
  const sockets: FakeSocket[] = []
  const client = new MarketWsClient({
    socketFactory: () => {
      const socket = new FakeSocket()
      sockets.push(socket)
      return socket
    },
    random: options.random ?? (() => 0.5),
    documentRef: options.documentRef ?? null,
  })
  return { client, sockets }
}

function startClient(client: MarketWsClient): void {
  client.start()
  vi.advanceTimersByTime(0)
}

describe('MarketWsClient', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-22T04:30:00Z'))
    useQuoteStore.getState().reset()
  })

  afterEach(() => {
    vi.useRealTimers()
    useQuoteStore.getState().reset()
  })

  it('subscribes on open and resubscribes desired instruments after reconnect', () => {
    const { client, sockets } = setup()
    const release = client.subscribe(INST)
    startClient(client)
    const first = sockets[0]
    expect(first).toBeDefined()
    expect(first?.sent).toEqual([])
    first?.open()
    expect(first?.subscribeFrames()).toEqual([
      { v: 1, type: 'subscribe', instrument_id: INST },
    ])
    expect(useQuoteStore.getState().connection).toBe('open')

    first?.serverClose()
    expect(useQuoteStore.getState().connection).toBe('reconnecting')
    vi.advanceTimersByTime(BASE_BACKOFF_MS)
    expect(sockets).toHaveLength(2)
    const second = sockets[1]
    second?.open()
    expect(second?.subscribeFrames()).toEqual([
      { v: 1, type: 'subscribe', instrument_id: INST },
    ])
    release()
    second?.serverClose()
    vi.advanceTimersByTime(BASE_BACKOFF_MS)
    sockets[2]?.open()
    expect(sockets[2]?.sent).toEqual([])
    client.stop()
  })

  it('validates frames, applies snapshots and monotonic quotes, and ignores junk', () => {
    const { client, sockets } = setup()
    client.subscribe(INST)
    startClient(client)
    const socket = sockets[0]
    socket?.open()

    socket?.deliver(envelope('snapshot', 5, '100'))
    expect(useQuoteStore.getState().quotes[INST]?.seq).toBe(5)

    socket?.deliver(envelope('quote', 6, '101'))
    expect(useQuoteStore.getState().quotes[INST]?.seq).toBe(6)
    expect(useQuoteStore.getState().quotes[INST]?.ltp).toBe('101')

    socket?.deliver(envelope('quote', 6, '999'))
    socket?.deliver(envelope('quote', 4, '999'))
    expect(useQuoteStore.getState().quotes[INST]?.ltp).toBe('101')

    // A snapshot resets the sequence baseline even when lower.
    socket?.deliver(envelope('snapshot', 2, '102'))
    expect(useQuoteStore.getState().quotes[INST]?.seq).toBe(2)

    // Invalid JSON / envelope / mismatched instrument are dropped.
    socket?.deliver('not json')
    socket?.deliver({ v: 1, type: 'quote', instrument_id: INST, payload: {} })
    socket?.deliver({ ...envelope('quote', 9, '999'), instrument_id: 'NSE:OTHER' })
    expect(useQuoteStore.getState().quotes[INST]?.seq).toBe(2)
    expect(useQuoteStore.getState().quotes[INST]?.ltp).toBe('102')

    // Frames for instruments that are not subscribed are dropped.
    socket?.deliver({
      ...envelope('quote', 10, '999'),
      instrument_id: 'NSE:OTHER',
      payload: { ...envelope('quote', 10, '999').payload, instrument_id: 'NSE:OTHER' },
    })
    expect(useQuoteStore.getState().quotes['NSE:OTHER']).toBeUndefined()

    // Heartbeats advance the liveness clock.
    vi.setSystemTime(new Date('2026-12-22T04:30:05Z'))
    socket?.deliver({
      v: 1,
      type: 'heartbeat',
      instrument_id: null,
      payload: null,
      ts: '2026-12-22T04:30:05Z',
    })
    expect(useQuoteStore.getState().lastHeartbeatAt).toBe(
      new Date('2026-12-22T04:30:05Z').getTime(),
    )
    client.stop()
  })

  it('ref-counts subscriptions and enforces the 200 subscriptions limit', () => {
    const { client, sockets } = setup()
    const releaseA = client.subscribe(INST)
    const releaseB = client.subscribe(INST)
    startClient(client)
    const socket = sockets[0]
    socket?.open()
    expect(socket?.sent).toHaveLength(1)

    releaseA()
    releaseA()
    socket?.serverClose()
    vi.advanceTimersByTime(BASE_BACKOFF_MS)
    sockets[1]?.open()
    expect(sockets[1]?.sent).toHaveLength(1)
    releaseB()
    sockets[1]?.serverClose()
    vi.advanceTimersByTime(BASE_BACKOFF_MS)
    sockets[2]?.open()
    expect(sockets[2]?.sent).toEqual([])

    const releases: Array<() => void> = []
    for (let i = 0; i < MAX_SUBSCRIPTIONS; i += 1) {
      releases.push(client.subscribe(`NSE:S${i}`))
    }
    const extra = client.subscribe('NSE:OVER')
    expect(sockets[2]?.sent).toHaveLength(MAX_SUBSCRIPTIONS)
    expect(
      sockets[2]?.subscribeFrames().some((f) => f.instrument_id === 'NSE:OVER'),
    ).toBe(false)
    extra()
    for (const release of releases) {
      release()
    }
    client.stop()
  })

  it('backs off exponentially with jitter and resets after a successful open', () => {
    const { client, sockets } = setup({ random: () => 0.5 })
    startClient(client)
    sockets[0]?.serverClose()
    expect(useQuoteStore.getState().connection).toBe('reconnecting')

    vi.advanceTimersByTime(BASE_BACKOFF_MS - 1)
    expect(sockets).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(sockets).toHaveLength(2)

    // Never opened: next delay doubles.
    sockets[1]?.serverClose()
    vi.advanceTimersByTime(BASE_BACKOFF_MS * 2 - 1)
    expect(sockets).toHaveLength(2)
    vi.advanceTimersByTime(1)
    expect(sockets).toHaveLength(3)
    sockets[2]?.serverClose()
    vi.advanceTimersByTime(BASE_BACKOFF_MS * 4)
    expect(sockets).toHaveLength(4)

    sockets[3]?.open()
    sockets[3]?.serverClose()
    vi.advanceTimersByTime(BASE_BACKOFF_MS)
    expect(sockets).toHaveLength(5)
    client.stop()
  })

  it('applies positive and negative jitter', () => {
    const high = setup({ random: () => 1 })
    startClient(high.client)
    high.sockets[0]?.serverClose()
    vi.advanceTimersByTime(BASE_BACKOFF_MS * 1.2 - 1)
    expect(high.sockets).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(high.sockets).toHaveLength(2)
    high.client.stop()

    useQuoteStore.getState().reset()
    const low = setup({ random: () => 0 })
    startClient(low.client)
    low.sockets[0]?.serverClose()
    vi.advanceTimersByTime(BASE_BACKOFF_MS * 0.8 - 1)
    expect(low.sockets).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(low.sockets).toHaveLength(2)
    low.client.stop()
  })

  it('forces reconnect and bumps wake epoch when the tab becomes visible', () => {
    const doc = new FakeVisibility()
    const { client, sockets } = setup({ documentRef: doc })
    startClient(client)
    sockets[0]?.open()
    client.subscribe(INST)
    expect(sockets[0]?.sent).toHaveLength(1)

    doc.emit('hidden')
    expect(sockets).toHaveLength(1)
    expect(useQuoteStore.getState().wakeEpoch).toBe(0)

    doc.emit('visible')
    expect(useQuoteStore.getState().wakeEpoch).toBe(1)
    expect(sockets).toHaveLength(2)
    expect(sockets[0]?.closedWith.at(-1)?.reason).toBe('visibility_wake')
    sockets[1]?.open()
    expect(sockets[1]?.subscribeFrames()).toEqual([
      { v: 1, type: 'subscribe', instrument_id: INST },
    ])

    client.stop()
    expect(useQuoteStore.getState().connection).toBe('closed')
    vi.advanceTimersByTime(BASE_BACKOFF_MS * 10)
    expect(sockets).toHaveLength(2)
  })
})
