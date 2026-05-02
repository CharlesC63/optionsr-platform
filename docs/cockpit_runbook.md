# Cockpit Operator Runbook

Audience: Charles. This is the daily-use guide for the OptionsR Cockpit. The cockpit is read-only in Wave H; Phase 4 enables write actions and adds an "Authorize writes" toggle.

## Daily check (≤ 5 min)

1. **Overview** (`/`). Confirm:
   - Broker pill is green (`CONNECTED`).
   - Daily PnL matches your independent IBKR cash-balance check within $5.
   - All eleven sleeves render. No sleeve in `ACTIVE` should have `last_signal_at` older than the expected cadence:
     - Daily sleeves (A, A2, B1, B3, B4, D, MR, QB) — within 24h of last close.
     - Intraday sleeves (I39, I78, 0DTE) — within 90 min during RTH.
   - Modal queue depth is 0 outside of nightly hypothesis cycles (23:00–02:00 ET).
2. **Health** (`/health`). All seven agents `OK`. No `ALARM` alarm states. `broker_disconnects_24h` ≤ 1.
3. **Positions** (`/positions`). Eyeball the U-PnL column. Anything more red than a normal max-loss should be investigated.

If any of the above is off, drill into the offending view.

## Per-view reference

### `/` Overview
NAV, daily PnL, sleeve grid, broker health, Modal queue depth, last hypothesis run timestamp. The sleeve grid is the fast visual scan: `ACTIVE` (green pill) + non-zero `pnl_today` is the live book.

### `/positions`
Live snapshot from the `optionsr-positions` table. Each row is one option spread or single-leg. `exit_trigger` shows what would close it: `TP` (take-profit), `SL` (stop), `TIME` (max-hold elapsed), `REGIME` (regime shift forces close).

### `/orders`
Latest 200 orders from `optionsr-orders`. Slippage is computed as `(fill - decision) / decision` in bps; a column of consistently-positive slippage on BUYs means Execution Agent is paying up — flag it.

### `/sleeves` and `/sleeves/:id`
Per-sleeve detail: rolling 30d cumulative PnL chart, gate-pass-rate (% of new-hypothesis gates the sleeve cleared in the last 30d), locked params, and a button to open the most recent walk-forward report (S3 presigned URL, valid 15 min).

### `/hypothesis`
Run history of the nightly Hypothesis Agent. `gate_verdict` of `PASS` means params were updated and a PR was opened. Check the `PR` link weekly to confirm the bot's auto-PRs are being merged or rejected by the human-loop checks.

### `/health`
Agent heartbeats, CloudWatch alarm list, broker disconnects (24h), Modal queue depth. The single most useful field is the heartbeat `Last Seen` column — anything > 2 minutes stale on the Risk or Execution agent is an incident.

### `/research`
S3 artifact browser for `optionsr-research-artifacts`. Filter by prefix (e.g. `sleeves/A/`). Each row is a presigned download link valid 15 min.

## Kill-switch procedure (Phase 4 — currently disabled)

When writes are enabled, the kill-switch lives at the top-right of the `/health` view. The full procedure:

1. Click `KILL ALL`. Confirm in the modal (typing the literal string `KILL`).
2. Cockpit POSTs `/api/admin/kill-switch`. Backend writes a `KILL` row into the `optionsr-control` DynamoDB table.
3. Risk Agent observes the row within ≤ 1 s and broadcasts a flat-all message; Execution Agent submits market orders to close every open position.
4. Wait ≤ 60 s. The `/positions` view should drain to zero.
5. Verify in IBKR TWS independently. **Do not trust the cockpit alone for confirmation.**

Until Phase 4, the route exists but returns 503. Use the existing CLI fallback in `agents/execution/scripts/flat_all.py` if you need to flatten manually.

## Sign-in

Cognito Hosted UI. URL: `https://cockpit.optionsr.<domain>/`. First-time:

1. Charles creates the user manually in the Cognito console (post `terraform apply`).
2. First sign-in prompts for password change and MFA enrolment (TOTP — use 1Password or Authy).
3. Subsequent sign-ins ask for username + password + 6-digit MFA code.

Tokens last 1 hour. The cockpit silently refreshes via the refresh token; if a 401 surfaces in the UI, sign in again.

## Troubleshooting

| Symptom | First check |
|---|---|
| All views show "loading…" forever | Cockpit container can't reach DynamoDB — check task IAM role + VPC endpoint |
| Broker pill stays red | Execution-agent heartbeat stale — check `/optionsr/execution` log group |
| Modal queue depth grows | Hypothesis Agent stuck — check `/optionsr/hypothesis` log group; restart task if needed |
| `/research` returns 0 items | S3 read permission on the task role, or wrong bucket env var |
| 503 on any `/api/admin/*` | Expected — write flag off until Phase 4 |
