// Deterministic mock replay dataset for NVDA, last 30 trading days, 5m bars.
// Phase 1 fallback when no real backtest output is present at
//   experiments/sleeve_a/replays/*.parquet
//
// Seeded PRNG so successive renders show the same chart.

import type {
  DecisionAction,
  IndicatorKey,
  IndicatorState,
  ReplayBar,
  ReplayDataset,
} from "@/lib/replay-types";

// ---------- seeded PRNG (mulberry32) ---------------------------------------
function mulberry32(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const SEED = 0xc0ffee;
const SYMBOL = "NVDA";
const TIMEFRAME = "5m" as const;
const TRADING_DAYS = 30;
const BARS_PER_DAY = 78; // 6.5h * 60min / 5min
const TOTAL_BARS = TRADING_DAYS * BARS_PER_DAY;
const START_PRICE = 880.0;

// Anchor the synthetic series to a fixed past timestamp so the data is
// stable across server restarts. We deliberately use a historical date
// (well before any current date) — real data will replace this in Phase 2.
const ANCHOR_TS = Date.UTC(2026, 2, 3, 13, 30) / 1000; // 2026-03-03 13:30Z

function tsAt(barIndex: number): number {
  const day = Math.floor(barIndex / BARS_PER_DAY);
  const bar = barIndex % BARS_PER_DAY;
  return ANCHOR_TS + day * 86400 + bar * 300;
}

function ema(prev: number, next: number, alpha: number): number {
  return prev * (1 - alpha) + next * alpha;
}

function pickRegime(rand: () => number, trend: number): ReplayBar["regime"] {
  if (Math.abs(trend) > 0.6) return trend > 0 ? "trend_up" : "trend_down";
  if (rand() < 0.15) return "vol_expansion";
  return "chop";
}

function generateBar(
  i: number,
  prev: { close: number; trend: number; emas: number[] },
  rand: () => number,
): ReplayBar {
  // Random walk with drift + occasional regime shift
  const drift = prev.trend * 0.25;
  const shock = (rand() - 0.5) * 1.6;
  const close = Math.max(50, prev.close + drift + shock);
  const high = close + Math.abs(rand()) * 0.8;
  const low = close - Math.abs(rand()) * 0.8;
  const open = prev.close;
  const volume = Math.round(20_000 + rand() * 80_000);

  const trend = ema(prev.trend, close - prev.close, 0.1);

  const emas = [
    ema(prev.emas[0], close, 2 / 11),
    ema(prev.emas[1], close, 2 / 21),
    ema(prev.emas[2], close, 2 / 61),
    ema(prev.emas[3], close, 2 / 121),
    ema(prev.emas[4], close, 2 / 253),
  ];

  // Indicator generation — deterministic and roughly aligned with regime.
  const regime = pickRegime(rand, trend);
  const aboveStack = close > emas[2] ? 1 : -1;
  const indicators: Record<IndicatorKey, IndicatorState> = {
    quant_pivots: {
      value: Math.round(close / 5) * 5,
      signal: rand() < 0.12 ? "fire" : "hold",
      weight: 0.12,
    },
    momentum_cont: {
      value: trend,
      signal:
        Math.abs(trend) > 0.4 ? "fire" : Math.abs(trend) > 0.2 ? "hold" : "null",
      weight: 0.18,
    },
    reversal: {
      value: rand() * 2 - 1,
      signal: rand() < 0.07 ? "fire" : "null",
      weight: 0.1,
    },
    raf: {
      value: rand(),
      signal:
        rand() < 0.08 && regime !== "chop" ? "fire" : "hold",
      weight: 0.18,
    },
    ten_x: {
      value: aboveStack,
      signal: aboveStack > 0 ? "fire" : "hold",
      weight: 0.16,
    },
    hilo_pro: {
      value: (close - low) / Math.max(0.01, high - low),
      signal: rand() < 0.1 ? "fire" : "hold",
      weight: 0.13,
    },
    squeeze_ultra: {
      value: rand(),
      signal: rand() < 0.06 ? "fire" : "null",
      weight: 0.13,
    },
  };

  // Confluence = sum of weights for indicators whose signal == 'fire'
  const confluence_score = (
    Object.keys(indicators) as IndicatorKey[]
  ).reduce(
    (s, k) =>
      indicators[k].signal === "fire" ? s + indicators[k].weight : s,
    0,
  );

  // Decision logic — mirrors the simplified Phase 1 bot rules.
  let decision_action: DecisionAction = "NO_OP";
  let reason = "";
  const gates_passed: string[] = [];
  const gates_failed: string[] = [];

  if (confluence_score >= 0.5 && regime === "trend_up") {
    // simulate per-name $300 cap check
    const sizing = Math.min(280, confluence_score * 600);
    if (sizing <= 300) gates_passed.push("per_name_$300");
    else gates_failed.push("per_name_$300");
    if (i % BARS_PER_DAY < 60) gates_passed.push("daily_2pct_loss");
    else gates_failed.push("daily_2pct_loss");
    if (gates_failed.length === 0) {
      decision_action = "ENTER_LONG";
      reason = `Confluence ${(confluence_score * 100).toFixed(0)}% in ${regime} regime; momentum + 10X + RAF firing.`;
    } else {
      decision_action = "SKIP_BLOCKED";
      reason = `Halted: ${gates_failed.join(", ")}.`;
    }
  } else if (confluence_score >= 0.5 && regime === "trend_down") {
    decision_action = "ENTER_SHORT";
    gates_passed.push("per_name_$300", "daily_2pct_loss");
    reason = `Bearish confluence in down-trend regime.`;
  } else if (confluence_score >= 0.3) {
    decision_action = "SKIP_NO_SIGNAL";
    reason = `Confluence ${(confluence_score * 100).toFixed(0)}% under 50% threshold.`;
  } else {
    decision_action = "NO_OP";
    reason = `No confluence — ${
      Object.values(indicators).filter((s) => s.signal === "fire").length
    }/7 indicators firing.`;
  }

  // Periodic exit signals to make replay interesting
  if (i > 5 && i % 47 === 0 && decision_action === "NO_OP") {
    decision_action = "EXIT";
    reason = "Time-stop: 4-hour max-hold reached on prior entry.";
    gates_passed.push("time_stop");
  }

  const ev =
    decision_action === "ENTER_LONG" || decision_action === "ENTER_SHORT"
      ? confluence_score * 220 - 60
      : 0;
  const winRate = 0.45 + confluence_score * 0.2;
  const payoff = 1.6;
  // Kelly fraction = winRate - (1 - winRate) / payoff
  const kelly = Math.max(0, winRate - (1 - winRate) / payoff);

  return {
    ts: tsAt(i),
    symbol: SYMBOL,
    open,
    high,
    low,
    close,
    volume,
    regime,
    indicators,
    confluence_score,
    sleeves_qualified: confluence_score >= 0.5 ? ["A"] : [],
    decision_action,
    decision_payload:
      decision_action === "ENTER_LONG"
        ? {
            side: "long",
            strike: Math.round(close / 5) * 5,
            expiry: new Date((ANCHOR_TS + 14 * 86400) * 1000)
              .toISOString()
              .slice(0, 10),
            contracts: 1,
          }
        : decision_action === "ENTER_SHORT"
          ? {
              side: "short",
              strike: Math.round(close / 5) * 5,
              expiry: new Date((ANCHOR_TS + 14 * 86400) * 1000)
                .toISOString()
                .slice(0, 10),
              contracts: 1,
            }
          : {},
    ev: Math.round(ev * 100) / 100,
    win_rate_prior: Math.round(winRate * 1000) / 1000,
    payoff_ratio: payoff,
    kelly_fraction: Math.round(kelly * 1000) / 1000,
    sizing_dollars: Math.round(kelly * 300 * 100) / 100,
    gates_passed,
    gates_failed,
    reason,
    ema_10: emas[0],
    ema_20: emas[1],
    ema_60: emas[2],
    ema_120: emas[3],
    ema_252: emas[4],
  };
}

let CACHED: ReplayDataset | null = null;

export function getMockReplayDataset(): ReplayDataset {
  if (CACHED) return CACHED;

  const rand = mulberry32(SEED);
  const bars: ReplayBar[] = [];
  let prev = {
    close: START_PRICE,
    trend: 0.0,
    emas: [START_PRICE, START_PRICE, START_PRICE, START_PRICE, START_PRICE],
  };
  for (let i = 0; i < TOTAL_BARS; i++) {
    const bar = generateBar(i, prev, rand);
    bars.push(bar);
    prev = {
      close: bar.close,
      trend: (bar.close - bar.open) * 0.5 + prev.trend * 0.5,
      emas: [bar.ema_10, bar.ema_20, bar.ema_60, bar.ema_120, bar.ema_252],
    };
  }

  CACHED = {
    symbol: SYMBOL,
    timeframe: TIMEFRAME,
    source: "MOCK",
    generated_at: new Date().toISOString(),
    notes:
      "Deterministic synthetic NVDA 5m series — replace with experiments/sleeve_a/replays/*.parquet output in Phase 2.",
    bars,
  };
  return CACHED;
}
