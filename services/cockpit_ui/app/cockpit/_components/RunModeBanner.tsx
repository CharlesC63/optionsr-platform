import type { RunMode } from "@/lib/types";

const LABEL: Record<RunMode, string> = {
  backtest: "BACKTEST",
  live_shadow: "LIVE-SHADOW",
  live: "LIVE",
};

const STYLE: Record<RunMode, string> = {
  // Restrained: backtest = neutral, live_shadow = primary, live = error/warn.
  backtest: "border-border bg-surface-alt text-text-muted",
  live_shadow: "border-primary/40 bg-primary/10 text-primary",
  live: "border-error bg-error/10 text-error",
};

export function RunModeBanner({ mode }: { mode: RunMode }) {
  return (
    <div
      className={`flex items-center gap-2 rounded border px-2 py-1 text-xs font-medium ${STYLE[mode]}`}
      role="status"
      aria-label={`Run mode: ${LABEL[mode]}`}
    >
      <span className="mono">●</span>
      <span>RUN MODE: {LABEL[mode]}</span>
      {mode === "live" && (
        <span className="ml-1 text-text-muted">
          — real capital at risk; kill-switch armed
        </span>
      )}
    </div>
  );
}
