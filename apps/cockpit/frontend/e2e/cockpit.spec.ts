import { test, expect } from "@playwright/test";

/**
 * Smoke E2E covering the auth flow + the three highest-traffic views.
 *
 * Strategy: stub /api/* via route handlers so this runs against a static
 * built bundle without LocalStack or Cognito.
 */

const overview = {
  nav: 100000,
  daily_pnl: 250.5,
  daily_pnl_pct: 0.25,
  sleeves: [
    {
      sleeve_id: "B1",
      name: "Sleeve B1",
      status: "PAPER",
      pnl_today: 50,
      pnl_30d: 800,
      open_positions: 1,
      last_signal_at: new Date().toISOString(),
    },
  ],
  open_position_count: 1,
  broker_connected: true,
  broker_last_heartbeat: new Date().toISOString(),
  modal_queue_depth: 0,
  last_hypothesis_run_at: new Date().toISOString(),
  feature_flag_writes: false,
};

const sleeveDetail = {
  sleeve_id: "B1",
  name: "Sleeve B1",
  status: "PAPER",
  pnl_today: 50,
  pnl_30d: 800,
  open_positions: 1,
  last_signal_at: new Date().toISOString(),
  pnl_30d_series: [
    { date: "2026-04-01", pnl: 100, cumulative: 100 },
    { date: "2026-04-02", pnl: -50, cumulative: 50 },
  ],
  gate_pass_rate_30d: 0.85,
  locked_params: { kelly_fraction: 0.125 },
  last_walk_forward_report_key: "sleeves/B1/wf.html",
};

const research = [
  {
    key: "sleeves/B1/wf.html",
    sleeve: "B1",
    size_bytes: 2048,
    last_modified: new Date().toISOString(),
    presigned_url: "https://example/r",
  },
];

test("sign-in flow → overview → sleeve detail → research", async ({ page }) => {
  await page.route("**/api/config", (r) =>
    r.fulfill({
      json: {
        version: "0.1.0",
        feature_flag_writes: false,
        cognito_user_pool_id: "us-east-1_TEST",
        cognito_app_client_id: "client123",
        cognito_region: "us-east-1",
      },
    }),
  );
  await page.route("**/api/overview", (r) => r.fulfill({ json: overview }));
  await page.route("**/api/sleeves/B1", (r) => r.fulfill({ json: sleeveDetail }));
  await page.route("**/api/research*", (r) => r.fulfill({ json: research }));

  // Pretend we just came back from the Cognito Hosted UI with tokens.
  await page.addInitScript(() => {
    localStorage.setItem("cockpit.access_token", "fake-access");
    localStorage.setItem("cockpit.id_token", "fake-id");
  });

  await page.goto("/");
  await expect(page.getByText("OPTIONSR · COCKPIT")).toBeVisible();
  await expect(page.getByText("CONNECTED")).toBeVisible();
  await expect(page.getByText("$100,000.00")).toBeVisible();

  // Drill into Sleeve B1
  await page.getByRole("link", { name: "Sleeves" }).click();
  await page.goto("/sleeves/B1");
  await expect(page.getByText(/Locked Params/)).toBeVisible();
  await expect(page.getByText(/kelly_fraction/)).toBeVisible();

  // Research
  await page.getByRole("link", { name: "Research" }).click();
  await expect(page.getByText("sleeves/B1/wf.html")).toBeVisible();
});
