import type { KillSwitchState } from "@/lib/live-types";

export const MOCK_KILL_SWITCH: KillSwitchState = {
  active: false,
  changed_at: "2026-05-01T00:00:00Z",
  reason: "system idle — no halt requested",
  source: "system",
};
