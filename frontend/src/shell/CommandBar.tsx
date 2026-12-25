import { useEffect, useMemo, useRef, useState } from 'react'

import { searchInstruments, type Instrument } from '../data/rest'
import { isGoFocusShortcut } from '../lib/hotkeys'
import {
  MODULE_FUNCTIONS,
  isModuleFunction,
  parseCommand,
  type ModuleFunction,
  type ParsedCommand,
} from './commandParser'

const FUNCTION_HINTS: Record<ModuleFunction, string> = {
  WEI: 'Market Monitor',
  WATCHLIST: 'Watchlist',
  GP: 'Chart',
  DES: 'Company profile',
  EQS: 'Screener',
  SCANNER: 'Intraday Scanners',
  BACKTEST: 'Backtest',
  FILINGS: 'News & Filings',
}

interface Suggestion {
  key: string
  label: string
  hint: string
  value: string
}

interface CommandBarProps {
  onExecute: (command: ParsedCommand, replace: boolean) => void
}

export function CommandBar({ onExecute }: CommandBarProps) {
  const inputRef = useRef<HTMLInputElement | null>(null)
  const blurTimerRef = useRef<number | null>(null)
  const [value, setValue] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [showSuggestions, setShowSuggestions] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)
  const [instrumentResults, setInstrumentResults] = useState<Instrument[]>([])

  const clearBlurTimer = () => {
    if (blurTimerRef.current !== null) {
      window.clearTimeout(blurTimerRef.current)
      blurTimerRef.current = null
    }
  }

  useEffect(() => clearBlurTimer, [])

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (!isGoFocusShortcut(event)) {
        return
      }
      event.preventDefault()
      clearBlurTimer()
      inputRef.current?.focus()
      inputRef.current?.select()
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [])

  useEffect(() => {
    const trimmed = value.trim()
    const tokens = trimmed.toUpperCase().split(/\s+/).filter(Boolean)
    if (tokens.length !== 1 || trimmed.includes(' ')) {
      setInstrumentResults([])
      return
    }
    const token = tokens[0] ?? ''
    if (isModuleFunction(token)) {
      setInstrumentResults([])
      return
    }
    const query = token.includes(':') ? (token.split(':')[1] ?? '') : token
    if (query.length === 0) {
      setInstrumentResults([])
      return
    }
    let cancelled = false
    const timer = window.setTimeout(() => {
      searchInstruments(query, 6)
        .then((response) => {
          if (!cancelled) {
            setInstrumentResults(response.items)
          }
        })
        .catch(() => {
          if (!cancelled) {
            setInstrumentResults([])
          }
        })
    }, 150)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [value])

  const suggestions = useMemo<Suggestion[]>(() => {
    const trimmed = value.trim()
    const tokens = trimmed.toUpperCase().split(/\s+/).filter(Boolean)
    const result: Suggestion[] = []

    if (tokens.length === 0) {
      for (const fn of MODULE_FUNCTIONS) {
        result.push({
          key: `fn:${fn}`,
          label: fn,
          hint: FUNCTION_HINTS[fn],
          value: fn,
        })
      }
      return result
    }

    if (tokens.length === 1) {
      const token = tokens[0] ?? ''
      for (const fn of MODULE_FUNCTIONS) {
        if (fn.startsWith(token)) {
          result.push({
            key: `fn:${fn}`,
            label: fn,
            hint: FUNCTION_HINTS[fn],
            value: fn,
          })
        }
      }
      if (!isModuleFunction(token)) {
        for (const instrument of instrumentResults) {
          result.push({
            key: `inst:${instrument.instrument_id}`,
            label: instrument.instrument_id,
            hint: instrument.name ?? '',
            value: `${instrument.instrument_id} `,
          })
        }
      }
      return result
    }

    if (tokens.length === 2) {
      const fnPrefix = tokens[1] ?? ''
      for (const fn of MODULE_FUNCTIONS) {
        if (fn.startsWith(fnPrefix)) {
          result.push({
            key: `fn:${fn}`,
            label: fn,
            hint: FUNCTION_HINTS[fn],
            value: `${tokens[0] ?? ''} ${fn}`,
          })
        }
      }
    }
    return result
  }, [value, instrumentResults])

  const applySuggestion = (suggestion: Suggestion) => {
    clearBlurTimer()
    setValue(suggestion.value)
    setShowSuggestions(false)
    setActiveIndex(-1)
    setError(null)
    inputRef.current?.focus()
  }

  const execute = (replace: boolean) => {
    const parsed = parseCommand(value)
    if (!parsed.ok) {
      setError(parsed.error)
      return
    }
    clearBlurTimer()
    setError(null)
    setShowSuggestions(false)
    setActiveIndex(-1)
    onExecute(parsed.command, replace)
  }

  return (
    <div className="relative flex-1">
      <div className="flex items-center gap-2 border border-[#262626] bg-[#111111] px-2 py-1">
        <span className="text-xs font-bold text-[#FF9900]">&lt;GO&gt;</span>
        <input
          ref={inputRef}
          value={value}
          onChange={(event) => {
            clearBlurTimer()
            setValue(event.target.value)
            setError(null)
            setShowSuggestions(true)
            setActiveIndex(-1)
          }}
          onFocus={() => {
            clearBlurTimer()
            setShowSuggestions(true)
          }}
          onBlur={() => {
            clearBlurTimer()
            blurTimerRef.current = window.setTimeout(() => {
              blurTimerRef.current = null
              setShowSuggestions(false)
            }, 100)
          }}
          onKeyDown={(event) => {
            if (event.key === 'Escape') {
              event.preventDefault()
              if (showSuggestions && suggestions.length > 0) {
                setShowSuggestions(false)
              } else {
                inputRef.current?.blur()
              }
              return
            }
            if (event.key === 'ArrowDown') {
              event.preventDefault()
              if (suggestions.length > 0) {
                setShowSuggestions(true)
                setActiveIndex((index) =>
                  Math.min(index + 1, suggestions.length - 1),
                )
              }
              return
            }
            if (event.key === 'ArrowUp') {
              event.preventDefault()
              setActiveIndex((index) => Math.max(index - 1, -1))
              return
            }
            if (event.key === 'Tab' && showSuggestions) {
              const picked =
                suggestions[activeIndex] ?? suggestions[0] ?? null
              if (picked !== null) {
                event.preventDefault()
                applySuggestion(picked)
              }
              return
            }
            if (event.key === 'Enter') {
              event.preventDefault()
              if (showSuggestions && activeIndex >= 0) {
                const picked = suggestions[activeIndex]
                if (picked !== undefined) {
                  applySuggestion(picked)
                  return
                }
              }
              execute(event.ctrlKey || event.metaKey)
            }
          }}
          placeholder="NSE:RELIANCE GP   or   WEI"
          aria-label="GO command"
          autoComplete="off"
          spellCheck={false}
          className="w-full bg-transparent font-mono text-sm text-neutral-100 outline-none placeholder:text-neutral-600"
        />
      </div>
      {error !== null && (
        <div className="absolute left-0 top-full z-20 w-full border border-[#262626] border-t-0 bg-[#111111] px-2 py-1 text-xs text-rose-400">
          {error}
        </div>
      )}
      {showSuggestions && suggestions.length > 0 && error === null && (
        <ul className="absolute left-0 top-full z-20 max-h-64 w-full overflow-auto border border-[#262626] border-t-0 bg-[#111111] text-xs">
          {suggestions.map((suggestion, index) => (
            <li key={suggestion.key}>
              <button
                type="button"
                onMouseDown={(event) => {
                  event.preventDefault()
                  applySuggestion(suggestion)
                }}
                className={`flex w-full items-center justify-between px-2 py-1 text-left ${
                  index === activeIndex
                    ? 'bg-[#FF9900]/20 text-[#FF9900]'
                    : 'text-neutral-300 hover:bg-neutral-800'
                }`}
              >
                <span className="font-mono">{suggestion.label}</span>
                <span className="text-neutral-500">{suggestion.hint}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
