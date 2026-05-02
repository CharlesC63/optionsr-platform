import { describe, it, expect } from "vitest";
import { fmtNum, fmtPct, fmtUsd, pnlColor, timeSince, fmtDateTime } from "../src/lib/format";

describe("format helpers", () => {
  it("formats USD", () => {
    expect(fmtUsd(1234.5)).toBe("$1,234.50");
    expect(fmtUsd(-50)).toBe("-$50.00");
  });

  it("formats percent", () => {
    expect(fmtPct(0.123, 3)).toBe("0.123%");
  });

  it("formats numbers", () => {
    expect(fmtNum(1234.5, 0)).toBe("1,235");
  });

  it("colors PnL", () => {
    expect(pnlColor(1)).toContain("accent");
    expect(pnlColor(-1)).toContain("crit");
    expect(pnlColor(0)).toContain("slate");
  });

  it("handles null in time helpers", () => {
    expect(timeSince(null)).toBe("—");
    expect(timeSince(undefined)).toBe("—");
    expect(fmtDateTime(null)).toBe("—");
  });

  it("computes timeSince across scales", () => {
    const now = Date.now();
    expect(timeSince(new Date(now - 30 * 1000).toISOString())).toMatch(/s ago/);
    expect(timeSince(new Date(now - 5 * 60 * 1000).toISOString())).toMatch(/m ago/);
    expect(timeSince(new Date(now - 5 * 3600 * 1000).toISOString())).toMatch(/h ago/);
    expect(timeSince(new Date(now - 5 * 86400 * 1000).toISOString())).toMatch(/d ago/);
  });
});
