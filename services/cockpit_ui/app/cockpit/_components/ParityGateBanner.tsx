"use client";

import { useEffect, useState } from "react";
import type { ParityGateStatus } from "@/lib/types";

export function ParityGateBanner() {
  const [status, setStatus] = useState<ParityGateStatus | null>(null);

  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch("/api/parity-gate", { cache: "no-store" });
        if (res.ok) setStatus((await res.json()) as ParityGateStatus);
      } catch {
        /* ignore */
      }
    })();
  }, []);

  if (!status) return null;

  const total = status.indicators.length;
  const passing = status.indicators.filter(
    (i) => i.passed && !i.skipped,
  ).length;
  const skipped = status.indicators.filter((i) => i.skipped).length;
  const allowed = status.allowed;

  return (
    <details
      className={`rounded border ${
        allowed
          ? "border-success/40 bg-success/5"
          : "border-warning/40 bg-warning/5"
      }`}
    >
      <summary
        className="flex cursor-pointer items-center gap-3 px-3 py-1.5 text-xs"
        aria-label={`Parity gate ${allowed ? "open" : "blocking"}`}
      >
        <span className={allowed ? "text-success" : "text-warning"}>
          {allowed ? "●" : "▲"}
        </span>
        <span className="font-medium text-text">
          Parity Gate {allowed ? "OPEN" : "BLOCKING"}
        </span>
        <span className="text-text-muted">
          {passing}/{total} indicators passing
          {skipped > 0 ? ` · ${skipped} pending` : ""}
        </span>
        <span className="ml-auto text-text-faint">click for detail</span>
      </summary>
      <ul className="border-t border-border px-3 py-2 text-xs">
        {status.indicators.map((i) => (
          <li
            key={i.name}
            className="flex items-center gap-2 py-0.5"
            aria-label={`${i.name}: ${i.passed ? "passed" : i.skipped ? "skipped" : "failed"} — ${i.note}`}
          >
            <span
              className={
                i.passed
                  ? "text-success"
                  : i.skipped
                    ? "text-text-faint"
                    : "text-error"
              }
              aria-hidden
            >
              {i.passed ? "✓" : i.skipped ? "○" : "✕"}
            </span>
            <span className="mono w-44 text-text">{i.name}</span>
            <span className="text-text-muted">
              {i.parity_rate !== null
                ? `parity ${(i.parity_rate * 100).toFixed(1)}%`
                : "—"}
            </span>
            <span className="ml-2 truncate text-text-faint">{i.note}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}
