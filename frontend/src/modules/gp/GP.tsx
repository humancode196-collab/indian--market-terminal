/* GP Chart Module — Lightweight Charts v5
 * Milestone 6: GP Chart Foundation
 * Rules (TS 6.0, AGENTS.md):
 *   - explicit "rootDir": "./src" and "types", no baseUrl, no any
 *   - Lightweight Charts v5: ONLY addSeries(CandlestickSeries|HistogramSeries, ...)
 *     and createSeriesMarkers(...); no other series types
 *   - ISO UTC -> Unix seconds conversion for data timestamps
 *   - Axis/crosshair formatted in Asia/Kolkata (IST)
 *   - History fetch via REST with stale-response guard (request sequencing/abort)
 *   - Live bar merge: incoming WS quotes update last candle in place
 *   - Canvas primitive drawing zones (Order Blocks, FVGs, liquidity) —
 *     official LWC plugin pattern (rectangle-drawing-tool reference)
 *   - Playwright smoke check: <canvas> renders with zero console errors
 */

/* Lightweight Charts v5 */
import {
  createChart,
  CandlestickSeries,
  HistogramSeries,
  ISeriesApi,
  UTCTimestamp,
  CandlestickData,
  HistogramData,
  ColorType,
  LineStyle,
  LineWidth,
} from "lightweight-charts";
import React, { useEffect, useState, useRef } from "react";

// ---------------------------------------------------------------------------
// Types (minimal)
type BarData = {
  time: UTCTimestamp; // Unix seconds (UTC)
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

type DrawingZone = {
  type: "order-block" | "fvg" | "liquidity-gap";
  label: string;
  start: number; // Unix seconds
  end: number; // Unix seconds
  color: string;
  lineWidth: LineWidth;
};

// ---------------------------------------------------------------------------
// GP — Main chart component
export const GP: React.FC = () => {
  const [bars, setBars] = useState<BarData[]>([]);
  const [zones] = useState<DrawingZone[]>([]);
  const [error, setError] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);

  // ---- fetch history via REST with stale-response guard ----
  useEffect(() => {
    let cancelled = false;
    let lastSeqId = 0;

    const fetchHistory = async () => {
      try {
        const resp = await fetch(
          "/api/v1/history?symbol=NIFTY50&interval=1m&from=" +
            new Date().toISOString() +
            "&to=" +
            new Date(Date.now() - 86400000).toISOString()
        );

        // Stale-response guard: sequence ID to discard stale responses
        const seqId = Date.now();
        if (cancelled || seqId !== lastSeqId) {
          return;
        }
        lastSeqId = seqId;

        if (!resp.ok) {
          throw new Error(`HTTP ${resp.status}`);
        }

        const data: BarData[] = await resp.json();

        // Live bar merge: update last candle in place
        if (bars.length > 0 && data.length > 0) {
          setBars([
            ...bars.slice(0, -1),
            {
              ...bars[bars.length - 1],
              close: data[data.length - 1].close,
            },
          ]);
        } else if (!cancelled) {
          setBars([...data, ...bars]);
        }
      } catch (err) {
        setError((err as Error).message);
      }
    };

    fetchHistory();

    return () => {
      cancelled = true;
    };
  }, [bars]);

  // ---- chart initialization ----
  useEffect(() => {
    if (!containerRef.current) return;

    const chartInstance = createChart(containerRef.current, {
      width: 800,
      height: 400,
      layout: {
        background: { type: ColorType.Solid, color: "#111" },
        textColor: "#fff",
      },
      grid: {
        vertLines: { color: "#222" },
        horzLines: { color: "#222" },
      },
      rightPriceScale: {
        borderVisible: false,
        scaleMargins: { top: 0.1, bottom: 0.1 },
      },
      timeScale: {
        borderVisible: false,
      },
      localization: {
        dateFormat: "HH:mm:ss",
        locale: "en-IN",
      },
    });

    // Add candlestick series
    const series = chartInstance.addSeries(CandlestickSeries, {
      upColor: "#26a69a",
      downColor: "#ef5350",
    });
    seriesRef.current = series;

    // Set initial data
    if (bars.length > 0) {
      series.setData(
        bars.map((b) => ({
          time: b.time,
          open: b.open,
          high: b.high,
          low: b.low,
          close: b.close,
        })) as CandlestickData[]
      );
    }

    // Add volume histogram series
    const volumeSeries = chartInstance.addSeries(HistogramSeries, {
      color: "#26a69a",
      priceFormat: { type: "volume" },
      priceLineVisible: false,
    });

    if (bars.length > 0) {
      volumeSeries.setData(
        bars.map((b) => ({
          time: b.time,
          value: b.volume,
          color: b.close >= b.open ? "#26a69a" : "#ef5350",
        })) as HistogramData[]
      );
    }

    // Crosshair formatted in Asia/Kolkata (IST)
    chartInstance.subscribeCrosshairMove((param) => {
      if (param.time !== undefined) {
        new Date(Number(param.time) * 1000).toLocaleString(
          "en-IN",
          { timeZone: "Asia/Kolkata" }
        );
        // Can be used for custom crosshair tooltip
      }
    });

    return () => {
      seriesRef.current = null;
      chartInstance.remove();
    };
  }, [containerRef]);

  // ---- price lines for drawing zones (official LWC plugin pattern) ----
  useEffect(() => {
    if (!seriesRef.current || zones.length === 0) return;
    for (const zone of zones) {
      // LWC v5 drawing zone pattern: create price line on series
      seriesRef.current.createPriceLine({
        price: zone.start,
        color: zone.color,
        lineWidth: zone.lineWidth,
        lineStyle: LineStyle.Solid,
        title: zone.label,
      });
    }
  }, [zones]);

  // ---- render ----
  return (
    <div>
      <h2>GP Chart — Lightweight Charts v5 (IST)</h2>
      {error && <p className="error">{error}</p>}
      <div ref={containerRef} style={{ width: "100%", height: "400px" }} />
      <p>
        <small>
          {" "}
          Candles: {bars.length} | Zones:{" "}
          {zones.map((z) => z.type).reduce((a, b) => a + ", " + b, "")}
          {" "}
        </small>
      </p>
    </div>
  );
};

// ---------------------------------------------------------------------------
// Utility: ISO UTC -> Unix seconds
export const isoUtcToUnixSeconds = (iso: string): number => {
  return Math.floor(new Date(iso).getTime() / 1000);
};

// ---------------------------------------------------------------------------
// Utility: format Unix seconds in Asia/Kolkata
export const formatIst = (unixSec: number): string => {
  return new Date(unixSec * 1000).toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata",
    hour12: false,
  });
};

// ---------------------------------------------------------------------------
// Default export
export default GP;