"use client";

import { useEffect, useRef } from "react";
import type { ReplayBar } from "@/lib/replay-types";

interface Props {
  bars: ReplayBar[];
  selectedIndex: number;
  onSelect: (i: number) => void;
}

const ACTION_COLOR: Record<string, string> = {
  ENTER_LONG: "#6DAA45",
  ENTER_SHORT: "#D163A7",
  EXIT: "#BB653B",
  SKIP_BLOCKED: "#BB653B",
  SKIP_NO_SIGNAL: "#5A5957",
  NO_OP: "#393836",
};

// Canvas-rendered timeline strip — virtualised by definition (canvas drawing).
// Handles 30 days of 5m bars (~2,300 columns) at 60fps.
export function TimelineStrip({ bars, selectedIndex, onSelect }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;

  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    if (!canvas || !wrap) return;

    const draw = () => {
      const dpr = window.devicePixelRatio || 1;
      const w = wrap.clientWidth;
      const h = wrap.clientHeight;
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      canvas.style.width = `${w}px`;
      canvas.style.height = `${h}px`;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, w, h);
      // Background
      ctx.fillStyle = "#1C1B19";
      ctx.fillRect(0, 0, w, h);

      const colW = w / bars.length;
      bars.forEach((b, i) => {
        ctx.fillStyle = ACTION_COLOR[b.decision_action] ?? "#393836";
        const x = i * colW;
        const barH =
          b.decision_action === "NO_OP"
            ? h * 0.15
            : b.decision_action.startsWith("SKIP")
              ? h * 0.4
              : h * 0.85;
        ctx.fillRect(x, h - barH, Math.max(1, colW - 0.3), barH);
      });

      // Selection cursor
      if (selectedIndex >= 0 && selectedIndex < bars.length) {
        ctx.fillStyle = "#4F98A3";
        const x = selectedIndex * colW;
        ctx.fillRect(x - 1, 0, 2, h);
      }
    };

    draw();
    const ro = new ResizeObserver(draw);
    ro.observe(wrap);
    return () => ro.disconnect();
  }, [bars, selectedIndex]);

  function onClick(e: React.MouseEvent<HTMLDivElement>) {
    const wrap = wrapRef.current;
    if (!wrap) return;
    const rect = wrap.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const idx = Math.min(
      bars.length - 1,
      Math.max(0, Math.floor((x / rect.width) * bars.length)),
    );
    onSelectRef.current(idx);
  }

  return (
    <div
      ref={wrapRef}
      className="relative h-12 cursor-pointer rounded border border-border bg-surface"
      role="slider"
      aria-label="Decision timeline — click to jump to a bar"
      aria-valuemin={0}
      aria-valuemax={bars.length - 1}
      aria-valuenow={selectedIndex}
      onClick={onClick}
    >
      <canvas ref={canvasRef} className="absolute inset-0" />
      <div className="pointer-events-none absolute inset-0 flex items-center justify-between px-2 text-[10px] text-text-faint">
        <span>start</span>
        <span>{bars.length} bars</span>
        <span>end</span>
      </div>
    </div>
  );
}
