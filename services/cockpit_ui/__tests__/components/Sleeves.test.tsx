import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";

vi.mock("@/lib/db/queries", () => ({
  getSleeves: vi.fn(),
  getRecentDecisions: vi.fn(),
}));

vi.mock("@/app/_components/AppHeader", () => ({
  AppHeader: ({ active }: { active: string }) => (
    <header data-testid="app-header">{active}</header>
  ),
}));

import SleevesPage from "@/app/sleeves/page";
import { getRecentDecisions, getSleeves } from "@/lib/db/queries";

describe("SleevesPage", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("renders sleeve rows and groups decisions by sleeve_id", async () => {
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
        {
          sleeve_id: "I39",
          label: "39-Minute Intraday",
          status: "decayed",
          profit_factor: null,
          t_stat: null,
          decay: 0.9,
          last_evaluated_at: null,
        },
      ],
      meta: { source: "live" },
    });
    vi.mocked(getRecentDecisions).mockResolvedValue({
      data: [
        {
          id: "d1",
          sleeve_id: "A2",
          symbol: "NVDA",
          decided_at: "2026-05-03T14:00:00Z",
          action: "ENTER_LONG",
          confidence: 0.78,
          ev_haircut: 200,
          reason: "test",
        },
      ],
      meta: { source: "live" },
    });

    const ui = await SleevesPage();
    render(ui as React.ReactElement);
    expect(screen.getAllByText("A2").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Bear Scanner").length).toBeGreaterThan(0);
    expect(screen.getByText("ENTER_LONG")).toBeInTheDocument();
    expect(screen.getByText(/1 recent decision/)).toBeInTheDocument();
    expect(screen.getByText(/0 recent decisions/)).toBeInTheDocument();
  });
});
