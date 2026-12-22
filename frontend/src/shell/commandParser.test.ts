import { describe, expect, it } from 'vitest'

import { parseCommand } from './commandParser'

describe('parseCommand', () => {
  it('parses function-only commands', () => {
    expect(parseCommand('WEI')).toEqual({
      ok: true,
      command: {
        function: 'WEI',
        instrumentId: null,
        exchange: null,
        ticker: null,
      },
    })
    expect(parseCommand('  watchlist  ')).toEqual({
      ok: true,
      command: {
        function: 'WATCHLIST',
        instrumentId: null,
        exchange: null,
        ticker: null,
      },
    })
  })

  it('defaults omitted exchange to NSE', () => {
    expect(parseCommand('RELIANCE GP')).toEqual({
      ok: true,
      command: {
        function: 'GP',
        instrumentId: 'NSE:RELIANCE',
        exchange: 'NSE',
        ticker: 'RELIANCE',
      },
    })
  })

  it('parses explicit exchange and special characters', () => {
    expect(parseCommand('NSE:M&M WATCHLIST')).toEqual({
      ok: true,
      command: {
        function: 'WATCHLIST',
        instrumentId: 'NSE:M&M',
        exchange: 'NSE',
        ticker: 'M&M',
      },
    })
    expect(parseCommand('nse:bajaj-auto gp')).toEqual({
      ok: true,
      command: {
        function: 'GP',
        instrumentId: 'NSE:BAJAJ-AUTO',
        exchange: 'NSE',
        ticker: 'BAJAJ-AUTO',
      },
    })
    expect(parseCommand('BSE:500325 DES')).toEqual({
      ok: true,
      command: {
        function: 'DES',
        instrumentId: 'BSE:500325',
        exchange: 'BSE',
        ticker: '500325',
      },
    })
  })

  it('rejects invalid input', () => {
    expect(parseCommand('')).toEqual({
      ok: false,
      error: 'Enter a command',
    })
    expect(parseCommand('RELIANCE').ok).toBe(false)
    expect(parseCommand('RELIANCE UNKNOWN').ok).toBe(false)
    expect(parseCommand('NSE:bad! GP').ok).toBe(false)
    expect(parseCommand('NSE: GP').ok).toBe(false)
    expect(parseCommand('LSE:RELIANCE GP').ok).toBe(false)
    expect(parseCommand('NSE:A:B GP').ok).toBe(false)
    expect(parseCommand('NSE:RELIANCE GP EXTRA').ok).toBe(false)
  })
})
