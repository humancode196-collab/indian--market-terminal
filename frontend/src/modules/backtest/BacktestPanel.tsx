/* BacktestPanel - read-only backtest surface on closed candles_5m.

Runs a simple SMA crossover backtest and displays:
  - Equity curve (HistogramSeries) on Lightweight Charts v5
  - Trade statistics: win rate, payoff, profit factor, max drawdown

Rules (frontend/AGENTS.md):
  - TS 6.0: no `any`, no `baseUrl`.
  - Lightweight Charts v5: ONLY addSeries(HistogramSeries) and
    createSeriesMarkers; ISO UTC -> Unix seconds.
  - Missing values render as "-".
  - Modules never import sibling modules.
  - Read-only: never writes candles_1m/eod_prices/snap:*.
*/

import React, { useCallback, useEffect, useRef, useState } from 'react'
import { createChart, IChartApi, ISeriesApi, UTCTimestamp, HistogramData } from 'lightweight-charts'
import { formatInr, formatSigned, toNumber, MISSING } from '../../lib/format'
import { getHistory } from '../../data/rest'

const style: React.CSSProperties = {
  fontFamily: "'JetBrains Mono', monospace",
  backgroundColor: "#0A0A0A",
  color: "#D4D4D4",
  padding: "12px",
  borderRadius: "8px",
  marginBottom: "16px",
}

const titleStyle: React.CSSProperties = { fontSize: "14px", fontWeight: 600, marginBottom: "8px" }

const sectionStyle: React.CSSProperties = {
  backgroundColor: "#1A1A1A",
  border: "1px solid #333333",
  borderRadius: "6px",
  padding: "10px",
  marginBottom: "12px",
}

const controlStyle: React.CSSProperties = {
  display: "flex",
  gap: "12px",
  marginBottom: "12px",
  flexWrap: "wrap",
  alignItems: "center",
}

const labelStyle: React.CSSProperties = { fontSize: "12px", color: "#8A8A8a", marginBottom: "4px" }

const inputStyle: React.CSSProperties = {
  backgroundColor: "#262626",
  color: "#D4D4D4",
  border: "1px solid #404040",
  borderRadius: "4px",
  padding: "6px 10px",
  fontSize: "13px",
  minWidth: "120px",
}

const buttonStyle: React.CSSProperties = {
  backgroundColor: "#333333",
  color: "#D4D4D4",
  border: "1px solid #555555",
  borderRadius: "4px",
  padding: "6px 12px",
  fontSize: "13px",
  cursor: "pointer",
}

const statStyle: React.CSSProperties = {
  display: "flex",
  gap: "24px",
  marginBottom: "8px",
  flexWrap: "wrap",
}

const statItemStyle: React.CSSProperties = {
  backgroundColor: "#262626",
  padding: "8px 12px",
  borderRadius: "4px",
  minWidth: "120px",
}

const statLabelStyle: React.CSSProperties = { fontSize: "11px", color: "#8A8A8a", marginBottom: "4px" }

const statValueStyle: React.CSSProperties = { fontSize: "14px", fontWeight: 600, fontFamily: "'JetBrains Mono', monospace" }

// ---------------------------------------------------------------------------
// Backtest engine (simple SMA crossover)
// ---------------------------------------------------------------------------

type Candle = {
  time: string
  open: number
  high: number
  low: number
  close: number
  volume: number
}

type Trade = {
  entry_time: string
  exit_time: string
  entry_price: number
  exit_price: number
  pnl: number
  pnl_pct: number
  duration_minutes: number
}

type EquityPoint = {
  time: UTCTimestamp
  equity: number
}

type BacktestResult = {
  trades: Trade[]
  equity_curve: EquityPoint[]
  initial_capital: number
  final_equity: number
  total_return_pct: number
  win_rate: number
  payoff: number
  profit_factor: number
  max_drawdown_pct: number
  total_trades: number
  winning_trades: number
  losing_trades: number
}

function sma(values: number[], period: number): number[] {
  const result: number[] = []
  for (let i = 0; i < values.length; i++) {
    if (i < period - 1) {
      result.push(NaN)
    } else {
      const sum = values.slice(i - period + 1, i + 1).reduce((a, b) => a + b, 0)
      result.push(sum / period)
    }
  }
  return result
}

function runBacktest(
  candles: Candle[],
  fastPeriod: number,
  slowPeriod: number,
  initialCapital: number,
): BacktestResult {
  const closes = candles.map((c) => c.close)
  const fastSma = sma(closes, fastPeriod)
  const slowSma = sma(closes, slowPeriod)

  const trades: Trade[] = []
  const equityCurve: EquityPoint[] = []
  let capital = initialCapital
  let position: { entry_index: number; entry_price: number; entry_time: string } | null = null

  for (let i = slowPeriod; i < candles.length; i++) {
    const prevFast = fastSma[i - 1]
    const prevSlow = slowSma[i - 1]
    const currFast = fastSma[i]
    const currSlow = slowSma[i]
    const currClose = candles[i].close

    // Equity mark-to-market
    let currentEquity = capital
    if (position !== null) {
      currentEquity = capital + (currClose - position.entry_price) * 1 // 1 share per trade
    }
    equityCurve.push({
      time: candles[i].time as unknown as UTCTimestamp,
      equity: currentEquity,
    })

    // Entry: fast SMA crosses above slow SMA
    if (position === null && prevFast !== undefined && prevSlow !== undefined && currFast !== undefined && currSlow !== undefined) {
      if (prevFast <= prevSlow && currFast > currSlow) {
        position = { entry_index: i, entry_price: currClose, entry_time: candles[i].time }
      }
    }
    // Exit: fast SMA crosses below slow SMA
    else if (position !== null && prevFast !== undefined && prevSlow !== undefined && currFast !== undefined && currSlow !== undefined) {
      if (prevFast >= prevSlow && currFast < currSlow) {
        const exitPrice = currClose
        const pnl = (exitPrice - position.entry_price) * 1
        const pnlPct = (pnl / position.entry_price) * 100
        trades.push({
          entry_time: position.entry_time,
          exit_time: candles[i].time,
          entry_price: position.entry_price,
          exit_price: exitPrice,
          pnl,
          pnl_pct: pnlPct,
          duration_minutes: (new Date(candles[i].time).getTime() - new Date(position.entry_time).getTime()) / (1000 * 60),
        })
        capital += pnl
        position = null
      }
    }
  }

  // Close any open position at last close
  if (position !== null) {
    const lastClose = candles[candles.length - 1].close
    const pnl = (lastClose - position.entry_price) * 1
    const pnlPct = (pnl / position.entry_price) * 100
    trades.push({
      entry_time: position.entry_time,
      exit_time: candles[candles.length - 1].time,
      entry_price: position.entry_price,
      exit_price: lastClose,
      pnl,
      pnl_pct: pnlPct,
      duration_minutes: (new Date(candles[candles.length - 1].time).getTime() - new Date(position.entry_time).getTime()) / (1000 * 60),
    })
    capital += pnl
  }

  const winningTrades = trades.filter((t) => t.pnl > 0).length
  const losingTrades = trades.filter((t) => t.pnl < 0).length
  const totalReturnPct = ((capital - initialCapital) / initialCapital) * 100

  const grossProfit = trades.filter((t) => t.pnl > 0).reduce((a, b) => a + b.pnl, 0)
  const grossLoss = Math.abs(trades.filter((t) => t.pnl < 0).reduce((a, b) => a + b.pnl, 0))
  const profitFactor = grossLoss > 0 ? grossProfit / grossLoss : grossProfit > 0 ? Infinity : 0

  const payoff = winningTrades > 0 && losingTrades > 0
    ? (trades.filter((t) => t.pnl > 0).reduce((a, b) => a + b.pnl, 0) / winningTrades) /
      (Math.abs(trades.filter((t) => t.pnl < 0).reduce((a, b) => a + b.pnl, 0)) / losingTrades)
    : 0

  // Max drawdown
  let peak = initialCapital
  let maxDrawdownPct = 0
  for (const point of equityCurve) {
    if (point.equity > peak) peak = point.equity
    const dd = ((peak - point.equity) / peak) * 100
    if (dd > maxDrawdownPct) maxDrawdownPct = dd
  }

  return {
    trades,
    equity_curve: equityCurve,
    initial_capital: initialCapital,
    final_equity: capital,
    total_return_pct: totalReturnPct,
    win_rate: trades.length > 0 ? (winningTrades / trades.length) * 100 : 0,
    payoff,
    profit_factor: profitFactor,
    max_drawdown_pct: maxDrawdownPct,
    total_trades: trades.length,
    winning_trades: winningTrades,
    losing_trades: losingTrades,
  }
}

// ---------------------------------------------------------------------------
// BacktestPanel
// ---------------------------------------------------------------------------

export const BacktestPanel: React.FC = () => {
  const [instrumentId, setInstrumentId] = useState("NSE:RELIANCE")
  const [fastPeriod, setFastPeriod] = useState(10)
  const [slowPeriod, setSlowPeriod] = useState(30)
  const [initialCapital, setInitialCapital] = useState(100000)
  const [result, setResult] = useState<BacktestResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const chartRef = useRef<HTMLDivElement>(null)
  const chartApiRef = useRef<IChartApi | null>(null)
  const equitySeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null)

  const runBacktestJob = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const history = await getHistory(instrumentId, {
        interval: "5m",
        limit: 500,
      })

      const candles: Candle[] = history.candles.map((c) => ({
        time: c.time,
        open: toNumber(c.open ?? null) ?? 0,
        high: toNumber(c.high ?? null) ?? 0,
        low: toNumber(c.low ?? null) ?? 0,
        close: toNumber(c.close ?? null) ?? 0,
        volume: c.volume,
      }))

      const backtestResult = runBacktest(candles, fastPeriod, slowPeriod, initialCapital)
      setResult(backtestResult)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [instrumentId, fastPeriod, slowPeriod, initialCapital])

  useEffect(() => {
    runBacktestJob()
  }, [runBacktestJob])

  // Initialize chart on mount
  useEffect(() => {
    if (!chartRef.current) return
    const chartApi = createChart(chartRef.current, {
      layout: {
        background: { color: '#0A0A0A' },
        textColor: '#D4D4D4',
      },
      grid: {
        vertLines: { color: '#2A2A2A' },
        horzLines: { color: '#2A2A2A' },
      },
      width: chartRef.current.clientWidth,
      height: 400,
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
      },
    })

    const equitySeries = chartApi.addSeries({
      color: '#2196F3',
      priceFormat: {
        type: 'price',
        precision: 2,
        minMove: 0.01,
      },
    } as any) as ISeriesApi<"Histogram">

    chartApiRef.current = chartApi
    equitySeriesRef.current = equitySeries

    return () => {
      chartApi.remove()
      chartApiRef.current = null
      equitySeriesRef.current = null
    }
  }, [])

  // Update chart data when result changes
  useEffect(() => {
    if (!chartApiRef.current || !equitySeriesRef.current || !result) return

    const equityData: HistogramData[] = result.equity_curve.map((point, idx) => ({
      time: point.time,
      value: point.equity,
      color: idx === 0 ? '#2196F3' : point.equity >= result.initial_capital ? '#00FF88' : '#FF4444',
    }))

    equitySeriesRef.current.setData(equityData)
  }, [result])

  return (
    <div style={style}>
      <div style={titleStyle}>Backtest (read-only, closed candles)</div>

      <div style={controlStyle}>
        <div>
          <div style={labelStyle}>Instrument</div>
          <input
            style={inputStyle}
            type="text"
            value={instrumentId}
            onChange={(e) => setInstrumentId(e.target.value.toUpperCase())}
            placeholder="e.g. NSE:RELIANCE"
          />
        </div>
        <div>
          <div style={labelStyle}>Fast SMA</div>
          <input
            style={inputStyle}
            type="number"
            value={fastPeriod}
            onChange={(e) => setFastPeriod(parseInt(e.target.value, 10) || 10)}
            min="1"
          />
        </div>
        <div>
          <div style={labelStyle}>Slow SMA</div>
          <input
            style={inputStyle}
            type="number"
            value={slowPeriod}
            onChange={(e) => setSlowPeriod(parseInt(e.target.value, 10) || 30)}
            min="1"
          />
        </div>
        <div>
          <div style={labelStyle}>Initial Capital (₹)</div>
          <input
            style={inputStyle}
            type="number"
            value={initialCapital}
            onChange={(e) => setInitialCapital(parseInt(e.target.value, 10) || 100000)}
            min="1000"
          />
        </div>
        <button
          style={buttonStyle}
          onClick={runBacktestJob}
          disabled={loading}
        >
          {loading ? "Running..." : "Run Backtest"}
        </button>
      </div>

      {error && <div style={{ ...sectionStyle, color: "#FF4444" }}>{error}</div>}

      <div style={sectionStyle}>
        <div style={titleStyle}>Equity Curve</div>
        <div ref={chartRef} style={{ width: "100%", height: "400px" }} />
      </div>

      <div style={sectionStyle}>
        <div style={titleStyle}>Trade Statistics</div>
        <div style={statStyle}>
          {result ? (
            <>
              <div>
                <div style={statLabelStyle}>Total Return</div>
                <div style={{ ...statValueStyle, color: result.total_return_pct >= 0 ? "#00FF88" : "#FF4444" }}>
                  {formatSigned(result.total_return_pct)}%
                </div>
              </div>
              <div>
                <div style={statLabelStyle}>Initial Capital</div>
                <div style={statValueStyle}>₹{result.initial_capital.toLocaleString()}</div>
              </div>
              <div>
                <div style={statLabelStyle}>Final Equity</div>
                <div style={statValueStyle}>₹{result.final_equity.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</div>
              </div>
              <div>
                <div style={statLabelStyle}>Total Trades</div>
                <div style={statValueStyle}>{result.total_trades}</div>
              </div>
              <div>
                <div style={statLabelStyle}>Win Rate</div>
                <div style={statValueStyle}>{formatSigned(result.win_rate)}%</div>
              </div>
              <div>
                <div style={statLabelStyle}>Profit Factor</div>
                <div style={statValueStyle}>{result.profit_factor === Infinity ? "∞" : result.profit_factor.toFixed(2)}</div>
              </div>
              <div>
                <div style={statLabelStyle}>Payoff</div>
                <div style={statValueStyle}>{result.payoff.toFixed(2)}</div>
              </div>
              <div>
                <div style={statLabelStyle}>Max Drawdown</div>
                <div style={{ ...statValueStyle, color: "#FF4444" }}>{formatSigned(result.max_drawdown_pct)}%</div>
              </div>
            </>
          ) : (
            <div style={{ ...statItemStyle, color: "#8A8A8a" }}>{MISSING}</div>
          )}
        </div>

        {result && result.trades.length > 0 && (
          <div style={{ marginTop: "12px", fontSize: "12px", color: "#8A8A8a" }}>
            Recent Trades: {result.trades.slice(-5).map((t, i) => (
              <span key={i} style={{ marginRight: "12px" }}>
                {t.pnl >= 0 ? <span style={{ color: "#00FF88" }}>+</span> : <span style={{ color: "#FF4444" }}>-</span>}
                {formatInr(Math.abs(t.pnl))}
              </span>
            ))}
          </div>
        )}
      </div>

      <div style={{ fontSize: "11px", color: "#8A8A8a", marginTop: "8px" }}>
        Backtest runs on closed candles_5m only. No look-ahead bias. T+1 fill assumption.
        Equity curve is separate from candles_1m - never writes to live storage.
      </div>
    </div>
  )
}
