import { fmtConfidence } from "@/lib/format";

const THRESHOLD = 0.65;

export function ConfidenceBar({ value }: { value: number }) {
  const pct = Math.min(Math.max(value, 0), 1) * 100;
  const passes = value >= THRESHOLD;
  return (
    <div className="w-full" aria-label={`Confidence ${fmtConfidence(value)}, threshold 0.65`}>
      <div className="flex items-baseline justify-between text-xs">
        <span className="text-text-muted">Confidence</span>
        <span
          className={`mono font-medium ${passes ? "text-success" : "text-warning"}`}
        >
          {fmtConfidence(value)}
          <span className="text-text-muted"> / 0.65</span>
        </span>
      </div>
      <div
        className="relative mt-1 h-1.5 w-full overflow-hidden rounded-full bg-surface-alt"
        role="meter"
        aria-valuemin={0}
        aria-valuemax={1}
        aria-valuenow={value}
      >
        <div
          className={`h-full ${passes ? "bg-success" : "bg-warning"}`}
          style={{ width: `${pct}%` }}
        />
        {/* 0.65 threshold marker */}
        <div
          className="absolute top-0 h-full w-px bg-text-faint"
          style={{ left: `${THRESHOLD * 100}%` }}
          aria-hidden
        />
      </div>
    </div>
  );
}
