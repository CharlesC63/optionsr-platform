import type { SleeveState } from "@/lib/live-types";

export const MOCK_SLEEVES: SleeveState[] = [
  {
    sleeve_id: "A2",
    label: "Bear Scanner",
    status: "armed",
    profit_factor: 1.84,
    t_stat: 2.91,
    decay: 0.12,
    last_evaluated_at: "2026-05-02T22:10:00Z",
  },
  {
    sleeve_id: "I39",
    label: "39-Minute Intraday",
    status: "armed",
    profit_factor: 1.42,
    t_stat: 2.05,
    decay: 0.21,
    last_evaluated_at: "2026-05-02T22:11:00Z",
  },
  {
    sleeve_id: "B1",
    label: "Vol Carry",
    status: "paused",
    profit_factor: 1.08,
    t_stat: 1.21,
    decay: 0.55,
    last_evaluated_at: "2026-05-02T22:12:00Z",
  },
  {
    sleeve_id: "B4",
    label: "SHAP-Driven Vol",
    status: "decayed",
    profit_factor: 0.92,
    t_stat: 0.81,
    decay: 0.78,
    last_evaluated_at: "2026-05-02T22:13:00Z",
  },
  {
    sleeve_id: "QB",
    label: "Quant Pivots Breakout",
    status: "armed",
    profit_factor: 1.62,
    t_stat: 2.44,
    decay: 0.18,
    last_evaluated_at: "2026-05-02T22:14:00Z",
  },
];
