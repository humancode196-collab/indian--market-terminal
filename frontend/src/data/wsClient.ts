import { WSEnvelopeSchema } from '../contracts/validators'
import { useQuoteStore } from './quoteStore'

const WS_OPEN = 1

export const MAX_SUBSCRIPTIONS = 200
export const BASE_BACKOFF_MS = 500
export const MAX_BACKOFF_MS = 15_000
export const BACKOFF_JITTER_RATIO = 0.2

function envString(key: string): string | undefined {
  const value: unknown = import.meta.env[key]
  return typeof value === 'string' && value.length > 0 ? value : undefined
}

export const DEFAULT_WS_URL =
  envString('VITE_WS_URL') ?? 'ws://127.0.0.1:8000/ws/market-data'

export interface SocketLike {
  readonly readyState: number
  send(data: string): void
  close(code?: number, reason?: string): void
  onopen: (() => void) | null
  onmessage: ((data: string) => void) | null
  onclose: (() => void) | null
  onerror: (() => void) | null
}

export type SocketFactory = (url: string) => SocketLike

export interface VisibilitySource {
  readonly visibilityState: string
  addEventListener(type: 'visibilitychange', listener: () => void): void
  removeEventListener(type: 'visibilitychange', listener: () => void): void
}

export interface MarketWsClientOptions {
  url?: string
  socketFactory?: SocketFactory
  random?: () => number
  documentRef?: VisibilitySource | null
}

function browserSocket(url: string): SocketLike {
  const ws = new WebSocket(url)
  const socket: SocketLike = {
    get readyState() {
      return ws.readyState
    },
    send: (data) => ws.send(data),
    close: (code, reason) => ws.close(code, reason),
    onopen: null,
    onmessage: null,
    onclose: null,
    onerror: null,
  }
  ws.onopen = () => socket.onopen?.()
  ws.onmessage = (event) => {
    if (typeof event.data === 'string') {
      socket.onmessage?.(event.data)
    }
  }
  ws.onclose = () => socket.onclose?.()
  ws.onerror = () => socket.onerror?.()
  return socket
}

export class MarketWsClient {
  private readonly url: string
  private readonly socketFactory: SocketFactory
  private readonly random: () => number
  private readonly doc: VisibilitySource | null
  private socket: SocketLike | null = null
  private desired = new Map<string, number>()
  private running = false
  private attempt = 0
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private connectTimer: ReturnType<typeof setTimeout> | null = null

  constructor(options: MarketWsClientOptions = {}) {
    this.url = options.url ?? DEFAULT_WS_URL
    this.socketFactory = options.socketFactory ?? browserSocket
    this.random = options.random ?? Math.random
    if (options.documentRef !== undefined) {
      this.doc = options.documentRef
    } else if (typeof document !== 'undefined') {
      this.doc = document as unknown as VisibilitySource
    } else {
      this.doc = null
    }
  }

  start(): void {
    if (this.running) {
      return
    }
    this.running = true
    this.attempt = 0
    this.doc?.addEventListener('visibilitychange', this.handleVisibilityChange)
    // Defer the first socket so a start/stop in the same tick (React
    // StrictMode remount) does not open a throwaway connection.
    this.connectTimer = setTimeout(() => {
      this.connectTimer = null
      this.connect()
    }, 0)
  }

  stop(): void {
    if (!this.running) {
      return
    }
    this.running = false
    this.clearTimers()
    this.doc?.removeEventListener(
      'visibilitychange',
      this.handleVisibilityChange,
    )
    const socket = this.socket
    this.socket = null
    if (socket !== null) {
      try {
        socket.close(1000, 'client_stop')
      } catch {
        // Socket already closed.
      }
    }
    useQuoteStore.getState().setConnection('closed')
  }

  subscribe(instrumentId: string): () => void {
    const count = this.desired.get(instrumentId) ?? 0
    if (count === 0) {
      if (this.desired.size >= MAX_SUBSCRIPTIONS) {
        return () => undefined
      }
      this.desired.set(instrumentId, 1)
      this.sendSubscribe(instrumentId)
    } else {
      this.desired.set(instrumentId, count + 1)
    }
    let released = false
    return () => {
      if (released) {
        return
      }
      released = true
      const current = this.desired.get(instrumentId) ?? 0
      if (current <= 1) {
        this.desired.delete(instrumentId)
      } else {
        this.desired.set(instrumentId, current - 1)
      }
    }
  }

  private connect(): void {
    if (!this.running) {
      return
    }
    this.clearTimers()
    useQuoteStore
      .getState()
      .setConnection(this.attempt === 0 ? 'connecting' : 'reconnecting')
    const socket = this.socketFactory(this.url)
    this.socket = socket
    socket.onopen = () => {
      if (this.socket !== socket) {
        return
      }
      this.handleOpen()
    }
    socket.onmessage = (data) => {
      if (this.socket !== socket) {
        return
      }
      this.handleMessage(data)
    }
    socket.onclose = () => {
      if (this.socket !== socket) {
        return
      }
      this.handleClose()
    }
    socket.onerror = () => {
      // Browsers follow onerror with onclose; reconnect is scheduled there.
    }
  }

  private handleOpen(): void {
    this.attempt = 0
    useQuoteStore.getState().setConnection('open')
    useQuoteStore.getState().markHeartbeat(Date.now())
    for (const instrumentId of this.desired.keys()) {
      this.sendSubscribe(instrumentId)
    }
  }

  private handleClose(): void {
    this.socket = null
    if (!this.running) {
      useQuoteStore.getState().setConnection('closed')
      return
    }
    useQuoteStore.getState().setConnection('reconnecting')
    this.scheduleReconnect()
  }

  private scheduleReconnect(): void {
    const base = Math.min(
      MAX_BACKOFF_MS,
      BASE_BACKOFF_MS * 2 ** this.attempt,
    )
    const jitter = base * BACKOFF_JITTER_RATIO * (this.random() * 2 - 1)
    const delay = Math.max(0, Math.round(base + jitter))
    this.attempt += 1
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      this.connect()
    }, delay)
  }

  private clearReconnect(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
  }

  private clearTimers(): void {
    this.clearReconnect()
    if (this.connectTimer !== null) {
      clearTimeout(this.connectTimer)
      this.connectTimer = null
    }
  }

  private sendSubscribe(instrumentId: string): void {
    if (this.socket === null || this.socket.readyState !== WS_OPEN) {
      return
    }
    this.socket.send(
      JSON.stringify({ v: 1, type: 'subscribe', instrument_id: instrumentId }),
    )
  }

  private handleMessage(raw: string): void {
    let json: unknown
    try {
      json = JSON.parse(raw)
    } catch {
      return
    }
    const parsed = WSEnvelopeSchema.safeParse(json)
    if (!parsed.success) {
      return
    }
    const envelope = parsed.data
    const store = useQuoteStore.getState()
    store.markHeartbeat(Date.now())

    if (envelope.type === 'snapshot' || envelope.type === 'quote') {
      const quote = envelope.payload
      if (quote === null) {
        return
      }
      if (
        envelope.instrument_id !== null &&
        envelope.instrument_id !== quote.instrument_id
      ) {
        return
      }
      if (!this.desired.has(quote.instrument_id)) {
        return
      }
      if (envelope.type === 'snapshot') {
        store.applySnapshot(quote)
      } else {
        store.applyQuote(quote)
      }
    }
  }

  private readonly handleVisibilityChange = (): void => {
    if (
      !this.running ||
      this.doc === null ||
      this.doc.visibilityState !== 'visible'
    ) {
      return
    }
    useQuoteStore.getState().bumpWakeEpoch()
    this.clearTimers()
    const oldSocket = this.socket
    this.socket = null
    if (oldSocket !== null) {
      try {
        oldSocket.close(1000, 'visibility_wake')
      } catch {
        // Socket already closed.
      }
    }
    this.attempt = 0
    this.connect()
  }
}

export const marketWs = new MarketWsClient()
