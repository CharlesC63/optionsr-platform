import type { Sleeve } from "@/lib/types";

const SLEEVE_LABEL: Record<Sleeve, string> = {
  A: "Sleeve A",
  B: "Sleeve B",
  C: "Sleeve C",
  D: "Sleeve D",
};

const SLEEVE_DESC: Record<Sleeve, string> = {
  A: "Momentum (primary allocation)",
  B: "Mean-reversion fade",
  C: "Theta harvest",
  D: "Index momentum",
};

// Restrained: all sleeves use neutral surface tones with a single accent
// border. Sleeve identity is encoded by letter + label, NOT by hue.
export function SleeveBadge({ sleeve }: { sleeve: Sleeve }) {
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded border border-border bg-surface-alt px-2 py-0.5 text-xs font-medium text-text"
      title={SLEEVE_DESC[sleeve]}
      aria-label={`${SLEEVE_LABEL[sleeve]} — ${SLEEVE_DESC[sleeve]}`}
    >
      <span aria-hidden className="text-primary">●</span>
      {SLEEVE_LABEL[sleeve]}
    </span>
  );
}
