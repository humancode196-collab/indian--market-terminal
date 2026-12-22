import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  API_BASE,
  RestError,
  addWatchlistItem,
  createWatchlist,
  deleteWatchlist,
  getHistory,
  listWatchlists,
  removeWatchlistItem,
  searchInstruments,
} from './rest'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('rest client', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    fetchMock.mockReset()
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('URL-encodes NSE:M&M for history and watchlist item paths', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        instrument_id: 'NSE:M&M',
        interval: '1m',
        candles: [
          {
            instrument_id: 'NSE:M&M',
            time: '2026-12-22T04:30:00+00:00',
            open: '100.0000',
            high: '102.0000',
            low: '99.0000',
            close: '101.5000',
            volume: 1000,
          },
        ],
      }),
    )
    const history = await getHistory('NSE:M&M', {
      interval: '1m',
      from: '2026-12-22T04:30:00Z',
      to: '2026-12-22T05:00:00Z',
      limit: 10,
    })
    expect(history.candles).toHaveLength(1)
    const historyCall = fetchMock.mock.calls[0]
    expect(historyCall?.[0]).toBe(
      `${API_BASE}/api/v1/history/NSE%3AM%26M?interval=1m&from=2026-12-22T04%3A30%3A00Z&to=2026-12-22T05%3A00%3A00Z&limit=10`,
    )

    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        id: 4,
        watchlist_id: 2,
        instrument_id: 'NSE:M&M',
        created_at: null,
      }),
    )
    const item = await addWatchlistItem(2, 'NSE:M&M')
    expect(item.instrument_id).toBe('NSE:M&M')
    const addCall = fetchMock.mock.calls[1]
    expect(addCall?.[0]).toBe(
      `${API_BASE}/api/v1/watchlists/2/items/NSE%3AM%26M`,
    )
    expect((addCall?.[1] as RequestInit).method).toBe('POST')

    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }))
    await removeWatchlistItem(2, 'NSE:M&M')
    const removeCall = fetchMock.mock.calls[2]
    expect(removeCall?.[0]).toBe(
      `${API_BASE}/api/v1/watchlists/2/items/NSE%3AM%26M`,
    )
    expect((removeCall?.[1] as RequestInit).method).toBe('DELETE')
  })

  it('handles instruments, watchlists, and health routes', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        items: [
          {
            instrument_id: 'NSE:M&M',
            exchange: 'NSE',
            symbol: 'M&M',
            name: 'Mahindra & Mahindra Ltd',
            isin: null,
            sector: null,
            active: true,
          },
        ],
        count: 1,
      }),
    )
    const found = await searchInstruments('M&M', 5)
    expect(found.items[0]?.instrument_id).toBe('NSE:M&M')
    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      `${API_BASE}/api/v1/instruments?q=M%26M&limit=5`,
    )

    fetchMock.mockResolvedValueOnce(
      jsonResponse([
        {
          id: 1,
          name: 'Core',
          items: [],
          created_at: null,
        },
      ]),
    )
    const lists = await listWatchlists()
    expect(lists[0]?.name).toBe('Core')

    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        { id: 3, name: 'New List', items: [], created_at: null },
        201,
      ),
    )
    const created = await createWatchlist('New List')
    expect(created.id).toBe(3)
    const createCall = fetchMock.mock.calls[2]
    expect((createCall?.[1] as RequestInit).method).toBe('POST')
    expect((createCall?.[1] as RequestInit).body).toBe(
      JSON.stringify({ name: 'New List' }),
    )

    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }))
    await deleteWatchlist(3)
    expect((fetchMock.mock.calls[3]?.[1] as RequestInit).method).toBe('DELETE')
  })

  it('throws RestError with backend detail and rejects malformed payloads', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ detail: 'instrument_not_found' }, 404),
    )
    await expect(addWatchlistItem(2, 'NSE:NOPE')).rejects.toMatchObject({
      name: 'RestError',
      status: 404,
      message: 'instrument_not_found',
    })

    fetchMock.mockResolvedValueOnce(jsonResponse({ items: 'wrong' }))
    await expect(searchInstruments('x')).rejects.toBeInstanceOf(RestError)

    fetchMock.mockResolvedValueOnce(
      new Response('<html>oops</html>', { status: 200 }),
    )
    await expect(searchInstruments('x')).rejects.toMatchObject({
      status: 200,
      message: 'invalid_response',
    })
  })
})
