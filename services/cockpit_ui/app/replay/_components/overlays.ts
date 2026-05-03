// Toggleable overlay state for the replay chart.
// Each key corresponds to one of the 7 TOS indicators or an extra layer.

export interface OverlayState {
  quant_pivots: boolean;
  ten_x: boolean;
  squeeze_ultra: boolean;
  hilo_pro: boolean;
  raf: boolean;
  reversal: boolean;
  momentum_cont: boolean;
  volume: boolean;
  ema_stack: boolean;
}

export const DEFAULT_OVERLAYS: OverlayState = {
  quant_pivots: true,
  ten_x: true,
  squeeze_ultra: false,
  hilo_pro: false,
  raf: true,
  reversal: false,
  momentum_cont: false,
  volume: true,
  ema_stack: true,
};

export const OVERLAY_LIST: ReadonlyArray<{
  key: keyof OverlayState;
  label: string;
  hotkey?: string;
}> = [
  { key: "quant_pivots", label: "Quant Pivots", hotkey: "1" },
  { key: "ten_x", label: "10X Bars", hotkey: "2" },
  { key: "squeeze_ultra", label: "Squeeze Ultra", hotkey: "3" },
  { key: "hilo_pro", label: "Hi/Lo Pro", hotkey: "4" },
  { key: "raf", label: "Ready Aim Fire", hotkey: "5" },
  { key: "reversal", label: "Reversal Signals", hotkey: "6" },
  { key: "momentum_cont", label: "Momentum Cont.", hotkey: "7" },
  { key: "ema_stack", label: "EMA Stack" },
  { key: "volume", label: "Volume" },
];
