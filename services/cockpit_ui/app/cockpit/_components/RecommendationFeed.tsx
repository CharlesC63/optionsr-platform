"use client";

import { useMemo, useState } from "react";
import type { TradeRecommendation, Sleeve } from "@/lib/types";
import { RecommendationCard } from "./RecommendationCard";

type Tab = "all" | "sleeve_a" | "high_confidence";

const TABS: ReadonlyArray<{ id: Tab; label: string; hint: string }> = [
  { id: "all", label: "All", hint: "Every live recommendation" },
  { id: "sleeve_a", label: "Sleeve A", hint: "Momentum sleeve only" },
  {
    id: "high_confidence",
    label: "Confidence ≥ 0.65",
    hint: "Recs that clear the auto-route threshold",
  },
];

export function RecommendationFeed({
  recs,
}: {
  recs: TradeRecommendation[];
}) {
  const [tab, setTab] = useState<Tab>("all");

  const filtered = useMemo(() => {
    if (tab === "sleeve_a") return recs.filter((r) => r.sleeve === "A");
    if (tab === "high_confidence")
      return recs.filter((r) => r.confidence >= 0.65);
    return recs;
  }, [recs, tab]);

  const counts = useMemo(
    () => ({
      all: recs.length,
      sleeve_a: recs.filter((r) => r.sleeve === ("A" satisfies Sleeve))
        .length,
      high_confidence: recs.filter((r) => r.confidence >= 0.65).length,
    }),
    [recs],
  );

  return (
    <section
      className="flex h-full flex-col"
      aria-label="Live trade recommendations feed"
    >
      <div className="flex items-baseline justify-between">
        <h2 className="text-lg font-semibold text-text">
          Live Recommendations
        </h2>
        <span className="text-xs text-text-muted">
          confidence ≥ 0.65 enters main feed
        </span>
      </div>

      <div
        role="tablist"
        aria-label="Recommendation streams"
        className="mt-3 flex gap-1 border-b border-border"
      >
        {TABS.map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            aria-label={t.hint}
            onClick={() => setTab(t.id)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm transition-colors ${
              tab === t.id
                ? "border-primary text-text"
                : "border-transparent text-text-muted hover:text-text"
            }`}
          >
            {t.label}
            <span className="ml-1.5 text-xs text-text-faint tabular-nums">
              ({counts[t.id]})
            </span>
          </button>
        ))}
      </div>

      <div className="mt-3 flex-1 space-y-3 overflow-y-auto pr-1">
        {filtered.length === 0 ? (
          <div className="rounded border border-dashed border-border bg-surface p-6 text-center text-sm text-text-muted">
            No recommendations match this stream right now.
          </div>
        ) : (
          filtered.map((r) => <RecommendationCard key={r.id} rec={r} />)
        )}
      </div>
    </section>
  );
}
