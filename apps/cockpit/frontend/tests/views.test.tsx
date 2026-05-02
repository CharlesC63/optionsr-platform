import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { OverviewView } from "../src/views/Overview";
import { PositionsView } from "../src/views/Positions";
import { OrdersView } from "../src/views/Orders";
import { HypothesisView } from "../src/views/Hypothesis";
import { HealthView } from "../src/views/Health";
import { ResearchView } from "../src/views/Research";
import { SleeveDetailView } from "../src/views/SleeveDetail";
import { StatusPill } from "../src/components/StatusPill";

function withProviders(ui: React.ReactNode, { route = "/" } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

const okFetch = (body: unknown) =>
  vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(body) });

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("StatusPill", () => {
  it("renders for each status variant", () => {
    const { rerender } = render(<StatusPill status="ACTIVE" />);
    expect(screen.getByTestId("status-pill")).toHaveTextContent("ACTIVE");
    rerender(<StatusPill status="PAPER" />);
    expect(screen.getByTestId("status-pill")).toHaveTextContent("PAPER");
    rerender(<StatusPill status="HOLD" />);
    expect(screen.getByTestId("status-pill")).toHaveTextContent("HOLD");
  });
});

describe("Overview view", () => {
  it("renders sleeves and broker status", async () => {
    vi.stubGlobal(
      "fetch",
      okFetch({
        nav: 100000,
        daily_pnl: 250.5,
        daily_pnl_pct: 0.25,
        sleeves: [
          {
            sleeve_id: "A",
            name: "Sleeve A",
            status: "ACTIVE",
            pnl_today: 100,
            pnl_30d: 1000,
            open_positions: 2,
            last_signal_at: new Date().toISOString(),
          },
        ],
        open_position_count: 2,
        broker_connected: true,
        broker_last_heartbeat: new Date().toISOString(),
        modal_queue_depth: 3,
        last_hypothesis_run_at: new Date().toISOString(),
        feature_flag_writes: false,
      }),
    );
    withProviders(<OverviewView />);
    await waitFor(() => expect(screen.getByText("$100,000.00")).toBeInTheDocument());
    expect(screen.getByText("CONNECTED")).toBeInTheDocument();
    expect(screen.getByText("DISABLED · Phase 4")).toBeInTheDocument();
  });

  it("renders error state on failed fetch", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 500,
        statusText: "Internal Server Error",
        json: () => Promise.resolve({}),
      }),
    );
    withProviders(<OverviewView />);
    await waitFor(() =>
      expect(screen.getByText(/error:/)).toBeInTheDocument(),
    );
  });
});

describe("Positions view", () => {
  it("renders empty state", async () => {
    vi.stubGlobal("fetch", okFetch([]));
    withProviders(<PositionsView />);
    await waitFor(() =>
      expect(screen.getByText(/no open positions/)).toBeInTheDocument(),
    );
  });

  it("renders position rows", async () => {
    vi.stubGlobal(
      "fetch",
      okFetch([
        {
          position_id: "p1",
          symbol: "NVDA",
          sleeve: "A",
          qty: 2,
          entry_price: 100,
          mark_price: 110,
          unrealized_pnl: 200,
          days_held: 3,
          exit_trigger: "TP",
          opened_at: new Date().toISOString(),
        },
      ]),
    );
    withProviders(<PositionsView />);
    await waitFor(() => expect(screen.getByText("NVDA")).toBeInTheDocument());
  });
});

describe("Orders view", () => {
  it("renders order rows", async () => {
    vi.stubGlobal(
      "fetch",
      okFetch([
        {
          order_id: "o1",
          perm_id: "1234",
          sleeve: "A",
          symbol: "NVDA",
          action: "BUY",
          qty: 1,
          status: "FILLED",
          decision_price: 100,
          fill_price: 100.05,
          slippage_bps: 5.0,
          submitted_at: new Date().toISOString(),
        },
      ]),
    );
    withProviders(<OrdersView />);
    await waitFor(() => expect(screen.getByText("FILLED")).toBeInTheDocument());
  });
});

describe("Hypothesis view", () => {
  it("renders runs", async () => {
    vi.stubGlobal(
      "fetch",
      okFetch([
        {
          run_id: "h1",
          started_at: new Date().toISOString(),
          finished_at: null,
          status: "PASSED",
          sleeves_touched: ["A"],
          params_changed: { A: { kelly: 0.125 } },
          gate_verdict: "PASS",
          pr_url: "https://example.com",
        },
      ]),
    );
    withProviders(<HypothesisView />);
    await waitFor(() => expect(screen.getByText("PASS")).toBeInTheDocument());
  });
});

describe("Health view", () => {
  it("renders agent table and alarms", async () => {
    vi.stubGlobal(
      "fetch",
      okFetch({
        agents: [
          {
            agent: "execution",
            last_seen: new Date().toISOString(),
            healthy: true,
            error_count_1h: 0,
          },
        ],
        alarms: [
          {
            name: "optionsr-foo",
            state: "ALARM",
            reason: "broke",
            updated_at: new Date().toISOString(),
          },
        ],
        broker_disconnects_24h: 0,
        modal_queue_depth: 1,
      }),
    );
    withProviders(<HealthView />);
    await waitFor(() => expect(screen.getByText("execution")).toBeInTheDocument());
    expect(screen.getByText("ALARM")).toBeInTheDocument();
  });
});

describe("Research view", () => {
  it("renders artifact rows", async () => {
    vi.stubGlobal(
      "fetch",
      okFetch([
        {
          key: "sleeves/A/x.html",
          sleeve: "A",
          size_bytes: 2048,
          last_modified: new Date().toISOString(),
          presigned_url: "https://s3.example/x",
        },
      ]),
    );
    withProviders(<ResearchView />);
    await waitFor(() => expect(screen.getByText("sleeves/A/x.html")).toBeInTheDocument());
  });

  it("renders empty state", async () => {
    vi.stubGlobal("fetch", okFetch([]));
    withProviders(<ResearchView />);
    await waitFor(() => expect(screen.getByText(/no artifacts/)).toBeInTheDocument());
  });
});

describe("Sleeve detail view", () => {
  it("renders chart and locked params", async () => {
    vi.stubGlobal(
      "fetch",
      okFetch({
        sleeve_id: "A",
        name: "Sleeve A",
        status: "ACTIVE",
        pnl_today: 100,
        pnl_30d: 500,
        open_positions: 2,
        last_signal_at: new Date().toISOString(),
        pnl_30d_series: [
          { date: "2026-04-01", pnl: 100, cumulative: 100 },
          { date: "2026-04-02", pnl: -50, cumulative: 50 },
        ],
        gate_pass_rate_30d: 0.85,
        locked_params: { kelly: 0.125 },
        last_walk_forward_report_key: "sleeves/A/r.html",
      }),
    );
    withProviders(
      <Routes>
        <Route path="/sleeves/:id" element={<SleeveDetailView />} />
      </Routes>,
      { route: "/sleeves/A" },
    );
    await waitFor(() => expect(screen.getByText(/Locked Params/)).toBeInTheDocument());
    expect(screen.getByText(/Sleeve A/)).toBeInTheDocument();
  });
});
