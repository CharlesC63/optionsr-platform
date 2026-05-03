"use client";

import { useEffect, useMemo, useRef } from "react";
import {
  ColorType,
  CrosshairMode,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type LineData,
  type Time,
} from "lightweight-charts";
import type { ReplayBar } from "@/lib/replay-types";
import type { OverlayState } from "./overlays";

interface Props {
  bars: ReplayBar[];
  selectedIndex: number;
  onSelect: (i: number) => void;
  overlays: OverlayState;
}

const COLORS = {
  bg: "#171614",
  grid: "#393836",
  text: "#797876",
  up: "#6DAA45",
  down: "#D163A7",
  primary: "#4F98A3",
  warning: "#BB653B",
  faint: "#5A5957",
};

function paint10x(bar: ReplayBar): { color: string; wick: string } {
  // 10X bars colored candles: green/red/yellow paint
  const sig = bar.indicators.ten_x.signal;
  if (sig === "fire") return { color: COLORS.up, wick: COLORS.up };
  if (sig === "hold")
    return { color: COLORS.warning, wick: COLORS.warning };
  return { color: COLORS.down, wick: COLORS.down };
}

export function ReplayChart({
  bars,
  selectedIndex,
  onSelect,
  overlays,
}: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  // Overlay series stored by key for toggleability
  const overlaySeriesRef = useRef<Record<string, ISeriesApi<"Line">>>({});
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;

  // Pre-compute chart-ready data (memoised to avoid re-mapping per render).
  const candleData = useMemo(
    () =>
      bars.map((b) => ({
        time: b.ts as Time,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
        color: overlays.ten_x ? paint10x(b).color : undefined,
        wickColor: overlays.ten_x ? paint10x(b).wick : undefined,
        borderColor: overlays.ten_x ? paint10x(b).color : undefined,
      })),
    [bars, overlays.ten_x],
  );

  const volumeData = useMemo(
    () =>
      bars.map((b) => ({
        time: b.ts as Time,
        value: b.volume,
        color: b.close >= b.open ? "#6DAA4540" : "#D163A740",
      })),
    [bars],
  );

  const emaSeries = useMemo(() => {
    const k = (sel: (b: ReplayBar) => number) =>
      bars.map((b) => ({ time: b.ts as Time, value: sel(b) })) as LineData[];
    return {
      ema_10: k((b) => b.ema_10),
      ema_20: k((b) => b.ema_20),
      ema_60: k((b) => b.ema_60),
      ema_120: k((b) => b.ema_120),
      ema_252: k((b) => b.ema_252),
    };
  }, [bars]);

  // ---- chart init -------------------------------------------------------
  useEffect(() => {
    if (!containerRef.current) return;
    const chart = createChart(containerRef.current, {
      layout: {
        background: { type: ColorType.Solid, color: COLORS.bg },
        textColor: COLORS.text,
        fontFamily:
          "ui-monospace, SFMono-Regular, Menlo, Monaco, monospace",
      },
      grid: {
        vertLines: { color: COLORS.grid },
        horzLines: { color: COLORS.grid },
      },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: COLORS.grid },
      timeScale: {
        borderColor: COLORS.grid,
        timeVisible: true,
        secondsVisible: false,
      },
      autoSize: true,
    });
    chartRef.current = chart;

    const candle = chart.addCandlestickSeries({
      upColor: COLORS.up,
      downColor: COLORS.down,
      wickUpColor: COLORS.up,
      wickDownColor: COLORS.down,
      borderVisible: false,
    });
    candleRef.current = candle;

    const vol = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "volume",
    });
    chart.priceScale("volume").applyOptions({
      scaleMargins: { top: 0.85, bottom: 0 },
    });
    volRef.current = vol;

    // Click handler: snap to nearest bar
    chart.subscribeClick((p) => {
      if (!p.time) return;
      const t = Number(p.time);
      // binary search would be nicer; bars are sorted asc by ts
      let lo = 0;
      let hi = bars.length - 1;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (bars[mid].ts < t) lo = mid + 1;
        else hi = mid;
      }
      onSelectRef.current(lo);
    });

    const ro = new ResizeObserver(() => {
      // autoSize handles it, but make sure
    });
    ro.observe(containerRef.current);

    return () => {
      ro.disconnect();
      chart.remove();
      chartRef.current = null;
      candleRef.current = null;
      volRef.current = null;
      overlaySeriesRef.current = {};
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []); // init once

  // ---- data sync --------------------------------------------------------
  useEffect(() => {
    candleRef.current?.setData(candleData);
  }, [candleData]);

  useEffect(() => {
    if (!overlays.volume) {
      volRef.current?.setData([]);
      return;
    }
    volRef.current?.setData(volumeData);
  }, [volumeData, overlays.volume]);

  // EMA ribbon overlay
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const keys: Array<keyof typeof emaSeries> = [
      "ema_10",
      "ema_20",
      "ema_60",
      "ema_120",
      "ema_252",
    ];
    if (!overlays.ema_stack) {
      keys.forEach((k) => {
        const s = overlaySeriesRef.current[k];
        if (s) {
          chart.removeSeries(s);
          delete overlaySeriesRef.current[k];
        }
      });
      return;
    }
    keys.forEach((k, idx) => {
      let s = overlaySeriesRef.current[k];
      if (!s) {
        s = chart.addLineSeries({
          color: COLORS.primary,
          lineWidth: 1,
          lineStyle: idx > 0 ? 1 : 0,
          priceLineVisible: false,
          lastValueVisible: false,
        });
        overlaySeriesRef.current[k] = s;
      }
      s.applyOptions({
        color:
          idx === 0
            ? COLORS.primary
            : idx === 1
              ? "#4F98A3CC"
              : idx === 2
                ? "#4F98A399"
                : idx === 3
                  ? "#4F98A366"
                  : "#4F98A340",
      });
      s.setData(emaSeries[k]);
    });
  }, [emaSeries, overlays.ema_stack]);

  // Quant Pivots horizontal lines (placed as price lines on candle series)
  useEffect(() => {
    const candle = candleRef.current;
    if (!candle) return;
    // Cast to access price-line APIs on the series
    const priceLineApi = candle as unknown as {
      removePriceLine: (line: unknown) => void;
      createPriceLine: (opts: Record<string, unknown>) => unknown;
    };
    const lines = (
      candle as unknown as { __priceLines?: unknown[] }
    ).__priceLines ?? [];
    lines.forEach((l) => priceLineApi.removePriceLine(l));
    if (!overlays.quant_pivots) {
      (candle as unknown as { __priceLines?: unknown[] }).__priceLines = [];
      return;
    }
    // Sample 4 distinct pivots from the dataset
    const pivots = Array.from(
      new Set(
        bars
          .map((b) => b.indicators.quant_pivots.value)
          .filter((v) => Number.isFinite(v)),
      ),
    )
      .sort((a, b) => a - b)
      .filter((_, i, arr) =>
        [
          Math.floor(arr.length * 0.2),
          Math.floor(arr.length * 0.4),
          Math.floor(arr.length * 0.6),
          Math.floor(arr.length * 0.8),
        ].includes(i),
      );
    const newLines = pivots.map((price) =>
      priceLineApi.createPriceLine({
        price,
        color: COLORS.faint,
        lineWidth: 1,
        lineStyle: 2,
        axisLabelVisible: true,
        title: `pivot ${price}`,
      }),
    );
    (candle as unknown as { __priceLines?: unknown[] }).__priceLines =
      newLines;
  }, [bars, overlays.quant_pivots]);

  // Bot entry/exit markers + RAF/Reversal/Squeeze/HiLo markers
  useEffect(() => {
    const candle = candleRef.current;
    if (!candle) return;

    type Marker = {
      time: Time;
      position: "aboveBar" | "belowBar" | "inBar";
      shape: "arrowUp" | "arrowDown" | "circle" | "square";
      color: string;
      text: string;
      size?: number;
    };
    const markers: Marker[] = [];

    bars.forEach((b) => {
      // Bot entry/exit markers — always on
      if (b.decision_action === "ENTER_LONG") {
        markers.push({
          time: b.ts as Time,
          position: "belowBar",
          shape: "arrowUp",
          color: COLORS.up,
          text: "▲ ENTRY",
          size: 2,
        });
      } else if (b.decision_action === "ENTER_SHORT") {
        markers.push({
          time: b.ts as Time,
          position: "aboveBar",
          shape: "arrowDown",
          color: COLORS.down,
          text: "▼ ENTRY",
          size: 2,
        });
      } else if (b.decision_action === "EXIT") {
        markers.push({
          time: b.ts as Time,
          position: "aboveBar",
          shape: "square",
          color: COLORS.warning,
          text: "✕ EXIT",
          size: 2,
        });
      }

      // RAF state badge
      if (overlays.raf && b.indicators.raf.signal === "fire") {
        markers.push({
          time: b.ts as Time,
          position: "aboveBar",
          shape: "circle",
          color: COLORS.primary,
          text: "RAF",
        });
      }
      // Reversal HOLB/LOHB
      if (overlays.reversal && b.indicators.reversal.signal === "fire") {
        markers.push({
          time: b.ts as Time,
          position: b.close > b.open ? "aboveBar" : "belowBar",
          shape: "circle",
          color: COLORS.warning,
          text: b.close > b.open ? "HOLB" : "LOHB",
        });
      }
      // Squeeze ultra dots
      if (
        overlays.squeeze_ultra &&
        b.indicators.squeeze_ultra.signal === "fire"
      ) {
        markers.push({
          time: b.ts as Time,
          position: "inBar",
          shape: "circle",
          color: COLORS.primary,
          text: "◆",
        });
      }
      // HiLo Pro at extremes
      if (overlays.hilo_pro && b.indicators.hilo_pro.signal === "fire") {
        markers.push({
          time: b.ts as Time,
          position: "belowBar",
          shape: "square",
          color: COLORS.faint,
          text: "Hi/Lo",
        });
      }
      // Momentum continuation chevrons
      if (
        overlays.momentum_cont &&
        b.indicators.momentum_cont.signal === "fire"
      ) {
        markers.push({
          time: b.ts as Time,
          position:
            b.indicators.momentum_cont.value > 0 ? "belowBar" : "aboveBar",
          shape:
            b.indicators.momentum_cont.value > 0 ? "arrowUp" : "arrowDown",
          color: COLORS.text,
          text: ">",
        });
      }
    });

    // Selected-bar highlight marker
    const sel = bars[selectedIndex];
    if (sel) {
      markers.push({
        time: sel.ts as Time,
        position: "aboveBar",
        shape: "circle",
        color: COLORS.primary,
        text: "▼ now",
        size: 2,
      });
    }
    // Sort markers ascending by time (lightweight-charts requirement)
    markers.sort((a, b) => Number(a.time) - Number(b.time));
    // Cast — setMarkers is on the candlestick series API
    (
      candle as unknown as { setMarkers: (m: Marker[]) => void }
    ).setMarkers(markers);
  }, [bars, selectedIndex, overlays]);

  return (
    <div
      ref={containerRef}
      className="h-full w-full"
      role="img"
      aria-label="Replay candlestick chart with bot decision markers"
    />
  );
}
