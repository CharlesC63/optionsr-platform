"use client";

import { useState } from "react";

export function KillSwitchButton() {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [state, setState] = useState<"idle" | "firing" | "fired" | "error">(
    "idle",
  );

  async function fire() {
    setState("firing");
    try {
      const res = await fetch("/api/kill-switch/trigger", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ confirm: true, reason }),
      });
      setState(res.ok ? "fired" : "error");
    } catch {
      setState("error");
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="rounded border border-error bg-error/10 px-3 py-1.5 text-xs font-semibold uppercase tracking-wide text-error transition-colors hover:bg-error/20"
        aria-label="Kill switch — flatten all positions"
      >
        ✕ KILL SWITCH
      </button>

      {open && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Confirm kill switch"
          className="fixed inset-0 z-50 flex items-center justify-center bg-background/80 p-4"
        >
          <div className="w-full max-w-md rounded border border-error bg-surface p-5">
            <h3 className="text-lg font-semibold text-error">
              Confirm Kill Switch
            </h3>
            <p className="mt-2 text-sm text-text-muted">
              This will halt all auto-routing, cancel open orders, and signal
              the execution layer to flatten positions. Phase 1 mock — does
              not actually fire — but please type a reason.
            </p>
            <label className="mt-4 block">
              <span className="block text-xs text-text-muted">
                Reason (required)
              </span>
              <textarea
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                rows={3}
                className="mt-1 w-full rounded border border-border bg-surface-alt px-2 py-1.5 text-sm text-text focus:border-primary"
                placeholder="e.g. unexpected market behavior at 14:32"
              />
            </label>
            {state === "fired" && (
              <div className="mt-3 rounded border border-success/40 bg-success/10 px-2 py-1.5 text-sm text-success">
                Kill switch acknowledged (mock). Auto-routing halted.
              </div>
            )}
            {state === "error" && (
              <div className="mt-3 rounded border border-error/40 bg-error/10 px-2 py-1.5 text-sm text-error">
                Failed to reach kill-switch endpoint.
              </div>
            )}
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => {
                  setOpen(false);
                  setState("idle");
                  setReason("");
                }}
                className="rounded border border-border bg-surface-alt px-3 py-1.5 text-sm text-text-muted hover:bg-border"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={fire}
                disabled={
                  reason.trim().length < 3 ||
                  state === "firing" ||
                  state === "fired"
                }
                className="rounded border border-error bg-error px-3 py-1.5 text-sm font-semibold text-background transition-colors hover:bg-error/90 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {state === "firing"
                  ? "Firing…"
                  : state === "fired"
                    ? "Fired"
                    : "Fire Kill Switch"}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
