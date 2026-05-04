import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";

vi.mock("@/lib/db/queries", () => ({
  getPositions: vi.fn(),
  getRegimeContext: vi.fn(),
  getSleeves: vi.fn(),
  getKillSwitchState: vi.fn(),
}));

vi.mock("@/app/_components/AppHeader", () => ({
  AppHeader: ({ active }: { active: string }) => (
    <header data-testid="app-header">{active}</header>
  ),
}));

import DashboardPage from "@/app/dashboard/page";
import {
  getKillSwitchState,
  getPositions,
  getRegimeContext,
  getSleeves,
} from "@/lib/db/queries";

describe("DashboardPage (server component)", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("renders LIVE banner and aggregated P&L from live positions", async () => {
    vi.mocked(getPositions).mockResolvedValue({
      data: [
        {
          id: "p1",
          symbol: "NVDA",
          side: "long",
          structure: "long_call",
          contracts: 1,
          strike: 100,
          expiry: "2026-06-20",
          entry_price: 1,
          current_price: 2,
          unrealized_pnl: 250,
          realized_pnl: 50,
          delta: 60,
          gamma: 4,
          theta: -2,
          vega: 5,
          dte: 30,
          distance_to_stop: -5,
          distance_to_target: 5,
        },
      ],
      meta: { source: "live" },
    });
    vi.mocked(getRegimeContext).mockResolvedValue({
      data: {
        generated_at: "2026-05-03T15:30:00Z",
        regime: "trend_up",
        gex_state: "positive_gex",
      },
      meta: { source: "live" },
    });
    vi.mocked(getSleeves).mockResolvedValue({
      data: [
        {
          sleeve_id: "A2",
          label: "Bear Scanner",
          status: "armed",
          profit_factor: 1.5,
          t_stat: 2.1,
          decay: 0.1,
          last_evaluated_at: "2026-05-02T22:10:00Z",
        },
      ],
      meta: { source: "live" },
    });
    vi.mocked(getKillSwitchState).mockResolvedValue({
      data: {
        active: false,
        changed_at: "2026-05-01T00:00:00Z",
        reason: "ok",
        source: "system",
      },
      meta: { source: "live" },
    });

    // Server components return Promises in tests — render the resolved
    // element after awaiting.
    const ui = await DashboardPage();
    render(ui as React.ReactElement);

    // multiple LIVE banners for each card
    expect(screen.getAllByText("LIVE").length).toBeGreaterThan(1);
    expect(screen.getByText("NVDA")).toBeInTheDocument();
    expect(screen.getByText("trend_up")).toBeInTheDocument();
    expect(screen.getByText(/ACTIVE — TRADING ALLOWED/)).toBeInTheDocument();
  });

  it("renders MOCK banner when fallback is used", async () => {
    vi.mocked(getPositions).mockResolvedValue({
      data: [],
      meta: { source: "mock", reason: "no-driver" },
    });
    vi.mocked(getRegimeContext).mockResolvedValue({
      data: {
        generated_at: "2026-05-03T15:30:00Z",
        regime: "unknown",
        gex_state: "neutral",
      },
      meta: { source: "mock", reason: "redis-miss" },
    });
    vi.mocked(getSleeves).mockResolvedValue({
      data: [],
      meta: { source: "mock" },
    });
    vi.mocked(getKillSwitchState).mockResolvedValue({
      data: {
        active: true,
        changed_at: "2026-05-03T15:00:00Z",
        reason: "operator halt",
        source: "operator",
      },
      meta: { source: "mock" },
    });

    const ui = await DashboardPage();
    render(ui as React.ReactElement);
    expect(screen.getAllByText(/MOCK · no-driver/).length).toBeGreaterThan(0);
    expect(screen.getByText(/MOCK · redis-miss/)).toBeInTheDocument();
    expect(screen.getByText("HALTED")).toBeInTheDocument();
  });
});
