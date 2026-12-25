export const MODULE_FUNCTIONS = [
  'WEI',
  'WATCHLIST',
  'GP',
  'DES',
  'EQS',
  'SCANNER',
  'BACKTEST',
  'FILINGS',
] as const

export type ModuleFunction = (typeof MODULE_FUNCTIONS)[number]

export const EXCHANGES = ['NSE', 'BSE'] as const

export type Exchange = (typeof EXCHANGES)[number]

export interface ParsedCommand {
  function: ModuleFunction
  instrumentId: string | null
  exchange: Exchange | null
  ticker: string | null
}

export type ParseResult =
  | { ok: true; command: ParsedCommand }
  | { ok: false; error: string }

const TICKER_RE = /^[A-Z0-9&-]+$/

export function isModuleFunction(value: string): value is ModuleFunction {
  return (MODULE_FUNCTIONS as readonly string[]).includes(value)
}

export function parseCommand(input: string): ParseResult {
  const tokens = input
    .trim()
    .toUpperCase()
    .split(/\s+/)
    .filter((token) => token.length > 0)

  if (tokens.length === 0) {
    return { ok: false, error: 'Enter a command' }
  }
  if (tokens.length > 2) {
    return {
      ok: false,
      error: 'Expected [EXCHANGE:]TICKER FUNCTION or FUNCTION',
    }
  }

  let functionToken: string
  let targetToken: string | null = null
  if (tokens.length === 1) {
    functionToken = tokens[0] as string
  } else {
    targetToken = tokens[0] as string
    functionToken = tokens[1] as string
  }

  if (!isModuleFunction(functionToken)) {
    return { ok: false, error: `Unknown function: ${functionToken}` }
  }

  if (targetToken === null) {
    return {
      ok: true,
      command: {
        function: functionToken,
        instrumentId: null,
        exchange: null,
        ticker: null,
      },
    }
  }

  const parts = targetToken.split(':')
  let exchange: Exchange = 'NSE'
  let ticker: string
  if (parts.length === 1) {
    ticker = parts[0] as string
  } else if (parts.length === 2) {
    const rawExchange = parts[0] as string
    if (rawExchange !== 'NSE' && rawExchange !== 'BSE') {
      return { ok: false, error: `Unknown exchange: ${rawExchange}` }
    }
    exchange = rawExchange
    ticker = parts[1] as string
  } else {
    return { ok: false, error: 'Invalid instrument' }
  }

  if (!TICKER_RE.test(ticker)) {
    return { ok: false, error: 'Invalid ticker' }
  }

  return {
    ok: true,
    command: {
      function: functionToken,
      instrumentId: `${exchange}:${ticker}`,
      exchange,
      ticker,
    },
  }
}
