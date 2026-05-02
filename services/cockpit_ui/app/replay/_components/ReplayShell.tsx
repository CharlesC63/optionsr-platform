"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import type { ReplayDataset } from "@/lib/replay-types";
import { DEFAULT_OVERLAYS, OVERLAY_LIST, type OverlayState } from "./overlays";
import { DecisionCard } from "./DecisionCard";
import { TimelineStrip } from "./TimelineStrip";

// Lightweight-charts is a client-only canvas lib; load it without SSR.
const ReplayChart = dynamic(
  () => import("./ReplayChart").then((m) => m.ReplayChart),
  { ssr: false, loading: () => <div className="h-full w-full bg-surface" /> },
);

const SPEEDS: readonly number[] = [0.25, 0.5, 1, 2, 4, 8];

export function ReplayShell({ data }: { data: ReplayDataset }) {
  const bars = data.bars;
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<number>(1);
  const [overlays, setOverlays] = useState<OverlayState>(DEFAULT_OVERLAYS);
  const playTimer = useRef<number | null>(null);

  // Play loop — interval scaled by speed.
  useEffect(() => {
    if (!playing) {
      if (playTimer.current) {
        window.clearInterval(playTimer.current);
        playTimer.current = null;
      }
      return;
    }
    // base 200ms per bar at 1x → 50ms at 4x, 800ms at 0.25x
    const interval = Math.max(20, 200 / speed);
    playTimer.current = window.setInterval(() => {
      setSelectedIndex((i) => {
        if (i + 1 >= bars.length) {
          setPlaying(false);
          return i;
        }
        return i + 1;
      });
    }, interval);
    return () => {
      if (playTimer.current) {
        window.clearInterval(playTimer.current);
        playTimer.current = null;
      }
    };
  }, [playing, speed, bars.length]);

  // Keyboard shortcuts: Space play/pause, ←/→ step, Shift+←/→ jump 1hr,
  // [ ] zoom (deferred — no-op for Phase 1), 1-7 toggle overlays.
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLElement &&
        (e.target.tagName === "INPUT" ||
          e.target.tagName === "TEXTAREA" ||
          e.target.tagName === "SELECT")
      )
        return;
      if (e.code === "Space") {
        e.preventDefault();
        setPlaying((p) => !p);
        return;
      }
      const stepBy = e.shiftKey ? 12 : 1; // 12 * 5m = 1hr
      if (e.key === "ArrowRight") {
        e.preventDefault();
        setSelectedIndex((i) => Math.min(bars.length - 1, i + stepBy));
        return;
      }
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        setSelectedIndex((i) => Math.max(0, i - stepBy));
        return;
      }
      // Overlay toggles 1-7
      const numKey = parseInt(e.key, 10);
      if (!Number.isNaN(numKey) && numKey >= 1 && numKey <= 7) {
        const overlay = OVERLAY_LIST.find((o) => o.hotkey === String(numKey));
        if (overlay) {
          setOverlays((s) => ({ ...s, [overlay.key]: !s[overlay.key] }));
        }
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [bars.length]);

  const selectedBar = bars[selectedIndex] ?? null;

  const stats = useMemo(() => {
    const counts = bars.reduce<Record<string, number>>((acc, b) => {
      acc[b.decision_action] = (acc[b.decision_action] ?? 0) + 1;
      return acc;
    }, {});
    return counts;
  }, [bars]);

  const stepBack = useCallback(
    () => setSelectedIndex((i) => Math.max(0, i - 1)),
    [],
  );
  const stepFwd = useCallback(
    () =>
      setSelectedIndex((i) => Math.min(bars.length - 1, i + 1)),
    [bars.length],
  );

  return (
    <div className="flex h-[calc(100vh-100px)] flex-col gap-2 p-3">
      {/* Top bar */}
      <div className="flex flex-wrap items-center gap-2 rounded border border-border bg-surface p-2 text-sm">
        <div className="mono font-medium text-text">
          {data.symbol} · {data.timeframe}
          {data.source === "MOCK" && (
            <span className="ml-2 rounded border border-warning/40 bg-warning/10 px-1.5 py-0.5 text-xs text-warning">
              MOCK
            </span>
          )}
        </div>
        <div className="text-xs text-text-muted">
          {bars.length} bars · {data.notes}
        </div>
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            onClick={() => setPlaying((p) => !p)}
            className="rounded border border-border bg-surface-alt px-2 py-1 text-xs hover:bg-border"
            aria-label={playing ? "Pause" : "Play"}
          >
            {playing ? "❚❚ Pause" : "▶ Play"}
          </button>
          <button
            type="button"
            onClick={stepBack}
            className="rounded border border-border bg-surface-alt px-2 py-1 text-xs hover:bg-border"
            aria-label="Step back one bar"
          >
            ◀ Step
          </button>
          <button
            type="button"
            onClick={stepFwd}
            className="rounded border border-border bg-surface-alt px-2 py-1 text-xs hover:bg-border"
            aria-label="Step forward one bar"
          >
            Step ▶
          </button>
          <select
            value={speed}
            onChange={(e) => setSpeed(Number(e.target.value))}
            className="rounded border border-border bg-surface-alt px-2 py-1 text-xs text-text"
            aria-label="Playback speed"
          >
            {SPEEDS.map((s) => (
              <option key={s} value={s}>
                {s}x
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Overlay toggles */}
      <div className="flex flex-wrap gap-1.5 rounded border border-border bg-surface p-2 text-xs">
        <span className="self-center text-text-muted">Overlays:</span>
        {OVERLAY_LIST.map((o) => {
          const on = overlays[o.key];
          return (
            <button
              key={o.key}
              type="button"
              onClick={() =>
                setOverlays((s) => ({ ...s, [o.key]: !s[o.key] }))
              }
              aria-pressed={on}
              className={`rounded border px-1.5 py-0.5 transition-colors ${
                on
                  ? "border-primary/60 bg-primary/15 text-primary"
                  : "border-border bg-surface-alt text-text-muted hover:text-text"
              }`}
              title={o.hotkey ? `Press ${o.hotkey} to toggle` : undefined}
            >
              {o.label}
              {o.hotkey && (
                <span className="ml-1 text-text-faint">[{o.hotkey}]</span>
              )}
            </button>
          );
        })}
        <span className="ml-auto self-center text-text-faint">
          Space play/pause · ←/→ step · Shift+←/→ jump 1h
        </span>
      </div>

      {/* Main: chart + decision card */}
      <div className="grid min-h-0 flex-1 gap-2 lg:grid-cols-[minmax(0,7fr)_minmax(0,3fr)]">
        <div className="min-h-0 rounded border border-border bg-surface">
          <ReplayChart
            bars={bars}
            selectedIndex={selectedIndex}
            onSelect={setSelectedIndex}
            overlays={overlays}
          />
        </div>
        <div className="min-h-0 overflow-y-auto rounded border border-border bg-surface p-3">
          <DecisionCard bar={selectedBar} />
        </div>
      </div>

      {/* Bottom: timeline + legend */}
      <div className="space-y-1">
        <TimelineStrip
          bars={bars}
          selectedIndex={selectedIndex}
          onSelect={setSelectedIndex}
        />
        <div className="flex flex-wrap gap-3 text-[11px] text-text-muted">
          <Legend color="#6DAA45" glyph="▲" label={`ENTER LONG (${stats.ENTER_LONG ?? 0})`} />
          <Legend color="#D163A7" glyph="▼" label={`ENTER SHORT (${stats.ENTER_SHORT ?? 0})`} />
          <Legend color="#BB653B" glyph="✕" label={`EXIT (${stats.EXIT ?? 0})`} />
          <Legend color="#BB653B" glyph="◆" label={`SKIP-BLOCKED (${stats.SKIP_BLOCKED ?? 0})`} />
          <Legend color="#5A5957" glyph="◇" label={`SKIP/NO-OP (${(stats.SKIP_NO_SIGNAL ?? 0) + (stats.NO_OP ?? 0)})`} />
        </div>
      </div>
    </div>
  );
}

function Legend({
  color,
  glyph,
  label,
}: {
  color: string;
  glyph: string;
  label: string;
}) {
  return (
    <span className="inline-flex items-center gap-1">
      <span aria-hidden style={{ color }} className="mono">
        {glyph}
      </span>
      <span>{label}</span>
    </span>
  );
}
