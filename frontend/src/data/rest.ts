import { z } from 'zod'

import {
  CandleSchema,
  WatchlistItemSchema,
  WatchlistSchema,
} from '../contracts/validators'

const INSTRUMENT_PATTERN = '^(NSE|BSE):[A-Z0-9&-]+$'

function envString(key: string): string | undefined {
  const value: unknown = import.meta.env[key]
  return typeof value === 'string' && value.length > 0 ? value : undefined
}

const DEFAULT_API_BASE = 'http://127.0.0.1:8000'

export const API_BASE = (envString('VITE_API_BASE') ?? DEFAULT_API_BASE).replace(
  /\/+$/,
  '',
)

export const INSTRUMENT_ID_RE = new RegExp(INSTRUMENT_PATTERN)

export type HistoryInterval = '1m' | '5m' | '15m' | '1d'

export const IntervalSchema = z.enum(['1m', '5m', '15m', '1d'])

const InstrumentSchema = z.object({
  instrument_id: z.string().regex(INSTRUMENT_ID_RE),
  exchange: z.string(),
  symbol: z.string(),
  name: z.string().nullable(),
  isin: z.string().nullable(),
  sector: z.string().nullable(),
  active: z.boolean(),
})

const InstrumentListSchema = z.object({
  items: z.array(InstrumentSchema),
  count: z.number().int(),
})

const HistoryResponseSchema = z.object({
  instrument_id: z.string().regex(INSTRUMENT_ID_RE),
  interval: IntervalSchema,
  candles: z.array(CandleSchema),
})

const WatchlistListSchema = z.array(WatchlistSchema)

const FundamentalsSchema = z.object({
  instrument_id: z.string().regex(INSTRUMENT_ID_RE),
  name: z.string(),
  isin: z.string(),
  sector: z.string().nullable(),
  description: z.string().nullable(),
  market_cap: z.union([z.number(), z.string(), z.null()]).nullable(),
  pe_ttm: z.union([z.number(), z.string(), z.null()]).nullable(),
  roe_ttm_pct: z.union([z.number(), z.string(), z.null()]).nullable(),
  week52_high: z.union([z.number(), z.string(), z.null()]).nullable(),
  week52_low: z.union([z.number(), z.string(), z.null()]).nullable(),
  periods: z.array(z.object({
    period_end: z.string(),
    period_type: z.enum(["quarter", "year"]),
    basis: z.enum(["consolidated", "standalone"]),
    audited: z.boolean().nullable(),
    revenue: z.union([z.number(), z.string(), z.null()]).nullable(),
    operating_profit: z.union([z.number(), z.string(), z.null()]).nullable(),
    net_profit: z.union([z.number(), z.string(), z.null()]).nullable(),
    diluted_eps: z.union([z.number(), z.string(), z.null()]).nullable(),
    total_equity: z.union([z.number(), z.string(), z.null()]).nullable(),
    total_debt: z.union([z.number(), z.string(), z.null()]).nullable(),
  })).optional(),
  source: z.string(),
  as_of: z.string().refine((value) => !Number.isNaN(Date.parse(value)), "invalid datetime"),
  synthetic: z.boolean(),
  _sample_data: z.boolean().optional(),
})

const ScreenerRowSchema = z.object({
  instrument_id: z.string().regex(INSTRUMENT_ID_RE),
  name: z.string(),
  sector: z.string().nullable(),
  market_cap: z.union([z.number(), z.string(), z.null()]).nullable(),
  pe_ttm: z.union([z.number(), z.string(), z.null()]).nullable(),
  roe_ttm_pct: z.union([z.number(), z.string(), z.null()]).nullable(),
  week52_high: z.union([z.number(), z.string(), z.null()]).nullable(),
  week52_low: z.union([z.number(), z.string(), z.null()]).nullable(),
  ltp: z.union([z.number(), z.string(), z.null()]).nullable(),
  change: z.union([z.number(), z.string(), z.null()]).nullable(),
  change_pct: z.union([z.number(), z.string(), z.null()]).nullable(),
  _sample_data: z.boolean().optional(),
})

const ScreenerResponseSchema = z.array(ScreenerRowSchema)

const HealthLiveSchema = z.object({
  status: z.string(),
})

export type Instrument = z.infer<typeof InstrumentSchema>
export type InstrumentListResponse = z.infer<typeof InstrumentListSchema>
export type HistoryResponse = z.infer<typeof HistoryResponseSchema>
export type Watchlist = z.infer<typeof WatchlistSchema>
export type WatchlistItem = z.infer<typeof WatchlistItemSchema>
export type Fundamentals = z.infer<typeof FundamentalsSchema>
export type ScreenerRow = z.infer<typeof ScreenerRowSchema>
export type HealthLive = z.infer<typeof HealthLiveSchema>

export interface HistoryQuery {
  interval?: HistoryInterval
  from?: string
  to?: string
  limit?: number
}

export class RestError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'RestError'
    this.status = status
  }
}

function encodeInstrumentId(instrumentId: string): string {
  return encodeURIComponent(instrumentId)
}

function buildQuery(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') {
      search.set(key, String(value))
    }
  }
  const query = search.toString()
  return query.length > 0 ? `?${query}` : ''
}

async function throwRestError(response: Response): Promise<never> {
  let message = 'request_failed'
  try {
    const body: unknown = await response.json()
    if (
      typeof body === 'object' &&
      body !== null &&
      'detail' in body &&
      typeof body.detail === 'string'
    ) {
      message = body.detail
    }
  } catch {
    // Keep generic message for non-JSON error bodies.
  }
  throw new RestError(response.status, message)
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE'
  body?: unknown
}

function buildInit(options: RequestOptions): RequestInit {
  const init: RequestInit = {
    method: options.method ?? 'GET',
    headers: { Accept: 'application/json' },
  }
  if (options.body !== undefined) {
    init.headers = {
      Accept: 'application/json',
      'Content-Type': 'application/json',
    }
    init.body = JSON.stringify(options.body)
  }
  return init
}

async function request<T>(
  path: string,
  schema: z.ZodType<T>,
  options: RequestOptions = {},
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, buildInit(options))
  if (!response.ok) {
    return throwRestError(response)
  }
  let payload: unknown
  try {
    payload = await response.json()
  } catch {
    throw new RestError(response.status, 'invalid_response')
  }
  const parsed = schema.safeParse(payload)
  if (!parsed.success) {
    throw new RestError(response.status, 'invalid_response')
  }
  return parsed.data
}

async function requestVoid(
  path: string,
  options: RequestOptions = {},
): Promise<void> {
  const response = await fetch(`${API_BASE}${path}`, buildInit(options))
  if (!response.ok) {
    return throwRestError(response)
  }
}

export async function searchInstruments(
  q: string,
  limit = 50,
): Promise<InstrumentListResponse> {
  const query = buildQuery({ q, limit })
  return request(`/api/v1/instruments${query}`, InstrumentListSchema)
}

export async function getHistory(
  instrumentId: string,
  query: HistoryQuery = {},
): Promise<HistoryResponse> {
  const search = buildQuery({
    interval: query.interval,
    from: query.from,
    to: query.to,
    limit: query.limit,
  })
  return request(
    `/api/v1/history/${encodeInstrumentId(instrumentId)}${search}`,
    HistoryResponseSchema,
  )
}

export async function listWatchlists(): Promise<Watchlist[]> {
  return request('/api/v1/watchlists', WatchlistListSchema)
}

export async function createWatchlist(name: string): Promise<Watchlist> {
  return request('/api/v1/watchlists', WatchlistSchema, {
    method: 'POST',
    body: { name },
  })
}

export async function getWatchlist(watchlistId: number): Promise<Watchlist> {
  return request(
    `/api/v1/watchlists/${encodeURIComponent(String(watchlistId))}`,
    WatchlistSchema,
  )
}

export async function renameWatchlist(
  watchlistId: number,
  name: string,
): Promise<Watchlist> {
  return request(
    `/api/v1/watchlists/${encodeURIComponent(String(watchlistId))}`,
    WatchlistSchema,
    { method: 'PATCH', body: { name } },
  )
}

export async function deleteWatchlist(watchlistId: number): Promise<void> {
  await requestVoid(
    `/api/v1/watchlists/${encodeURIComponent(String(watchlistId))}`,
    { method: 'DELETE' },
  )
}

export async function addWatchlistItem(
  watchlistId: number,
  instrumentId: string,
): Promise<WatchlistItem> {
  return request(
    `/api/v1/watchlists/${encodeURIComponent(String(watchlistId))}/items/${encodeInstrumentId(instrumentId)}`,
    WatchlistItemSchema,
    { method: 'POST' },
  )
}

export async function removeWatchlistItem(
  watchlistId: number,
  instrumentId: string,
): Promise<void> {
  await requestVoid(
    `/api/v1/watchlists/${encodeURIComponent(String(watchlistId))}/items/${encodeInstrumentId(instrumentId)}`,
    { method: 'DELETE' },
  )
}

export async function getHealthLive(): Promise<HealthLive> {
  return request('/api/v1/health/live', HealthLiveSchema)
}

export async function getFundamentals(instrumentId: string): Promise<Fundamentals> {
  return request(`/api/v1/fundamentals/${encodeInstrumentId(instrumentId)}`, FundamentalsSchema)
}

export interface ScreenerQuery {
  change_min?: number
  change_max?: number
  sector?: string
  min_market_cap?: number
}

export const FilingsItemSchema = z.object({
  headline: z.string(),
  content_type: z.string().nullable(),
  link: z.string().nullable(),
  source: z.string(),
  published_date: z.string(),
  category: z.string().nullable(),
})

export type FilingsItem = z.infer<typeof FilingsItemSchema>

const FilingsResponseSchema = z.object({
  items: z.array(FilingsItemSchema),
  count: z.number().int(),
  as_of: z.string(),
})

export async function getFilings(
  query: { from_date?: string; to_date?: string; limit?: number } = {},
): Promise<FilingsItem[]> {
  const search = buildQuery({
    from_date: query.from_date,
    to_date: query.to_date,
    limit: query.limit,
  })
  const response = await request(
    `/api/v1/filings${search}`,
    FilingsResponseSchema,
  )
  return response.items
}

export async function getScreener(query: ScreenerQuery = {}): Promise<ScreenerRow[]> {
  const search = buildQuery({
    change_min: query.change_min,
    change_max: query.change_max,
    sector: query.sector,
    min_market_cap: query.min_market_cap,
  })
  return request(`/api/v1/screener${search}`, ScreenerResponseSchema)
}
