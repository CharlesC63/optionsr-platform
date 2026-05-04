# Risk Agent

The Risk Agent is the gatekeeper between Signal Research and Execution in the
OptionsR multi-agent fund. It owns Quarter-Kelly tier sizing, the six pre-trade
EV gates, the book-level concentration / risk caps, and the durable no-trade
ledger.

## Responsibilities (Master Plan §2.5)

1. Consume `candidate_signal_batch` from Signal Research and run each candidate
   through the gauntlet:
   - **Operational gates** — circuit breakers, execution context (stale /
     stressed), sleeve and signal status, regime-band alignment.
   - **Six pre-trade EV gates** (§1.3 / §18.7) — EMA stack, ensemble score,
     tenor match, EV ≥ 0.05/$, P_win haircut survival, ≤ 15% spread.
   - **Quarter-Kelly tier sizing** (Lock 12) — base Kelly per tier × regime
     scalar × hard 0.75 cap → contract count.
   - **Book-level caps** (§2.5) — BP utilisation, per-name (5%), per-sleeve
     (25%), per-day risk (2%), gross / net delta, vega, SPX/SPY pair, pairwise
     correlations.

2. On approval: emit `trade_approval` durably to Execution and reserve buying
   power locally.

3. On rejection: emit `trade_rejection` to Execution + `no_trade_logged` to
   Monitor, persist a row in `risk_no_trade_ledger`.

4. Consume `fill_report` to update the in-memory portfolio and emit
   `position_delta` durably to Monitor + Orchestrator.

5. Track allocations, regime, execution context, circuit breakers, and the
   signal library in memory, refreshed by their respective pub/sub channels.

## Module layout

```
src/risk/
  __init__.py          — module marker, version
  __main__.py          — CLI / uvicorn entry point (port 8005)
  agent.py             — RiskAgent(BaseAgent) — supervised pubsub + outbox
  http_server.py       — synchronous /evaluate HTTP sidecar (port 8085)
  policies.py          — RiskSettings, RejectionReason enum, KellyTier
  kelly_sizing.py      — Quarter-Kelly tier ladder + regime scalar + caps
  portfolio_state.py   — Open positions / Greeks / BP tracker
  pre_trade_checks.py  — six EV gates + book caps + operational checks
  no_trade_ledger.py   — Postgres writer + wire payload renderers
```

### Path note (master plan vs repo)

Master Plan v2 §8 references `services/risk/`. The actual implementation
lives at **`agents/risk/`** because every other agent (Regime, Signal
Research, Execution, Monitor, Orchestrator) lives under `agents/` —
they are agent processes (BaseAgent + FastAPI app), not stateless
microservices. The CI coverage gate (`.github/workflows/ci.yml` Job 7)
is pinned to `agents/risk/src` to match the actual layout.

## /evaluate HTTP endpoint (cockpit ticket integration)

The Risk Agent is normally event-driven — `candidate_signal_batch` flows
through Redis pub/sub. For the cockpit's *discretionary trade ticket*
(scanner-optionsr) we expose a synchronous side-effect-free dry-run via
`POST /evaluate`:

```bash
# Run the sidecar locally on port 8085
uv run python -m risk.http_server

# Or pin a port via uvicorn directly
uv run uvicorn risk.http_server:app --port 8085

# Call it
curl -s http://localhost:8085/evaluate \
  -H 'content-type: application/json' \
  -d '{
    "candidate": {
      "signal_id": "manual-001",
      "sleeve_id": "A",
      "underlying": "SPY",
      "strategy_type": "long_call",
      "ema_stack_aligned": true,
      "ensemble_score": "12.0",
      "tenor_matched": true,
      "expected_ev_per_dollar": "0.10",
      "p_win_base": "0.60",
      "p_win_haircut": "0.55",
      "current_spread_pct": "0.05",
      "debit_per_contract": 1.25,
      "contract_multiplier": 100,
      "delta_per_contract": 0.30,
      "vega_per_contract": 0.05
    },
    "portfolio_snapshot": {
      "aum": 100000,
      "bp_remaining_dollars": 100000
    }
  }' | jq
```

Response shape:

```json
{
  "overall": "approve" | "reject",
  "gates": [
    {"gate_id": "gate_1_ema_stack", "passed": true,  "value": null, "threshold": null, "detail": "ema_stack ok"},
    {"gate_id": "gate_2_ensemble_score", "passed": true, "...": "..."},
    "...gates 3..6..."
  ],
  "sizing": {
    "tier": "validated",
    "contracts": 12,
    "kelly_fraction": 0.25,
    "sizing_scalar_applied": 1.0,
    "notional_dollars": 1500.0,
    "capped_by": null,
    "rationale": ["...trace lines..."]
  },
  "book_caps": {
    "per_name_remaining": 5000.0,
    "per_sleeve_remaining": 25000.0,
    "per_day_remaining": 2000.0,
    "vega_remaining": 1000.0
  },
  "no_trade_record": null
}
```

The endpoint is **side-effect free**: it does not write to Postgres,
does not publish to Redis, does not reserve buying power. It runs the
same `run_six_gates`, `run_book_caps`, and `compute_size` predicates the
live agent uses, so the dry-run can never drift from the production
decision.

## Run locally

```bash
uv sync
uv run python -m risk
curl http://localhost:8005/health
```

Environment variables — all prefixed `OPTIONSR_RISK_`:

| Variable                                 | Default | Purpose |
|------------------------------------------|---------|---------|
| `KELLY_CAP`                              | 0.75    | Hard cap on Kelly fraction (full-Kelly never authorised) |
| `BP_UTILIZATION_MAX`                     | 0.95    | Maximum BP utilisation before reject |
| `PER_NAME_CAP_PCT`                       | 0.05    | Per-underlying concentration cap |
| `PER_SLEEVE_CAP_PCT`                     | 0.25    | Per-sleeve concentration cap |
| `PER_DAY_RISK_CAP_PCT`                   | 0.02    | Per-day risk burn cap |
| `MAX_VEGA_PER_AUM`                       | 0.01    | Concurrent vega per IV-point cap |
| `SPX_SPY_PAIR_FACTOR`                    | 10      | SPX → SPY-equivalent factor for per-name aggregation |
| `EXECUTION_CONTEXT_MAX_AGE_S`            | 120     | Reject when context is older than this |
| `STARTING_AUM`                           | 10000   | Bootstrap AUM until first allocation_update |

## Wave-3 deliverables

- New asyncpg-backed Postgres state via migration **0005** (`risk_portfolio_state`,
  `risk_no_trade_ledger`, `risk_decisions`).
- Six pre-trade gates + book caps with ≥ 90% line coverage.
- Outbox dedup on every emitted message; ON CONFLICT replay safety in Postgres.

## Test commands

```bash
uv run pytest agents/risk/tests/ -q --no-cov
uv run ruff check agents/risk
uv run mypy agents/risk/src
```

See `optionsr_logs/MASTER_LOG.md` for the Wave-3 ship memo.
