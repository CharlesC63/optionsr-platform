import type { EVGateResult } from "@/lib/types";

export function EVGatesIndicator({ gates }: { gates: EVGateResult[] }) {
  const passCount = gates.filter((g) => g.passed).length;
  return (
    <div
      className="rounded border border-border bg-surface-alt p-3"
      aria-label={`EV pre-trade gates: ${passCount} of ${gates.length} passing`}
    >
      <div className="flex items-baseline justify-between">
        <span className="text-sm font-medium text-text">EV Pre-Trade Gates</span>
        <span
          className={`mono text-sm ${
            passCount === gates.length ? "text-success" : "text-warning"
          }`}
        >
          {passCount}/{gates.length}
        </span>
      </div>
      <ul className="mt-2 space-y-1.5">
        {gates.map((g) => (
          <li
            key={g.gate_name}
            className="flex items-start gap-2 text-xs"
            aria-label={`${g.gate_name}: ${g.passed ? "passed" : "failed"} — ${g.message}`}
          >
            <span
              aria-hidden
              className={`mt-0.5 inline-block ${g.passed ? "text-success" : "text-error"}`}
            >
              {g.passed ? "✓" : "✕"}
            </span>
            <span className="flex-1">
              <span className="text-text">{g.gate_name}</span>
              <span className="block text-text-muted">{g.message}</span>
            </span>
            <span className="mono text-text-faint">
              {g.value}
              {g.unit ?? ""}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
