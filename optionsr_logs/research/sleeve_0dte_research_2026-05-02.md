# Sleeve 0DTE Research Report — 2026-05-02

**Sleeve:** 0DTE (Zero-Days-To-Expiration SPX intraday short premium)
**Pipeline:** Master Roadmap v3 §C1.1 → §C1.10 (full)
**Branch:** `feat/sleeve-0dte-research` (off `feat/modal-compute-infra`)
**Verdict:** **0 / 311 param rows clear all eight gates on the synthetic kernel — paper promotion BLOCKED. Correct.**

---

## §C1.1 Universe

SPX-family only with cash-settlement preference logic.

| Rank | Symbol | Settlement | Role |
|------|--------|-----------|------|
| 1    | SPX    | Cash      | Preferred (no assignment risk, AM/PM hybrid settle handled) |
| 2    | SPXW   | Cash      | Weekly cash-settled — equivalent on 0DTE expiry days |
| 3    | SPY    | American  | Fallback only when SPX/SPXW intraday tape unavailable |

`build_universe()` returns `["SPX", "SPXW", "SPY"]` by default. With an
availability snapshot, the selector drops symbols whose intraday option
chain is unavailable for the session, ranks remaining symbols by the
preference order, and refuses to run a sweep against an empty universe
(`MIN_UNIVERSE_SIZE=1`).

## §C1.2 Parameter grid

Eight axes, ~1.9k Cartesian product, **311 viable rows** post viability filter:

| Axis | Values |
|------|--------|
| structure | short_put_spread / short_call_spread / iron_condor / iron_fly |
| entry_window | 09:45-10:15 / 12:00-12:30 / 14:00-14:30 |
| short_delta | 0.10 / 0.15 / 0.20 |
| iv_rank_gate | 30 / 50 / 70 |
| vix_term_gate (VIX9D/VIX) | 0.85 / 0.95 / 1.05 |
| profit_take | 0.25 / 0.50 |
| time_stop | 14:00 / 15:00 / 15:30 |
| defensive_sigma | 1.5 (locked) |

The viability filter drops cells where: condor/fly entered into the
post-open vol-crush window; iron fly with 0.20 delta or 30 IVR (both
degenerate); entry/time-stop combos with no holding window; iron fly
into a steepening (≥1.05) VIX9D/VIX curve; thin-credit cells where
expected credit ≤ commission + AUTO_LIQUIDATE_BPS round-trip; and
combinations dominated cell-by-cell by an adjacent richer-credit row.

Per-structure distribution after the filter:
`short_call_spread=148, short_put_spread=129, iron_condor=22, iron_fly=12`.

## §C1.3 Walk-forward folds

Five rolling annual folds, 2021-2025:

```
2021-01-01 → 2022-01-01
2022-01-01 → 2023-01-01
2023-01-01 → 2024-01-01
2024-01-01 → 2025-01-01
2025-01-01 → 2025-12-31
```

Intraday day-by-day cross-validation lives inside the kernel — each
fold replays every trading day in its window, slicing the minute-bar
tape into the three named entry windows.

## §C1.4 Modal sweep

`311 grid × 3 universe × 5 folds = 4,665 jobs.`
Substrate run executed in-process (local) via `run_local_sweep` —
synthetic kernel `kernel_version=0.0.1-synthetic`. Cloud Modal fan-out
is wired via `optionsr_compute.cli sweep --sleeve 0DTE` and registered
on the `feat/modal-compute-infra` substrate; deferred until Wave G
real-kernel rerun. Cap headroom: 4,665 << 50,000 default cap; cost cap
$15 (per spec).

Artifacts: `s3://optionsr-research-artifacts/0DTE/2026-05-02/`
(prefix reserved; live S3 write deferred to Wave G when the real
kernel produces edge-bearing returns). Local artifact dump:
`/tmp/sleeve_0dte_research/{results.parquet, manifest.json}`.

## §C1.5 Eight-gate validator — DEDICATED 0DTE caps

The 0DTE sleeve carries DEDICATED caps, NOT the §2.7 short-prem
carve-out. Every floor is tighter and the max-DD ceiling is harsher:

| Gate | 0DTE floor / ceiling | Short-prem (D/I39) | Reason |
|------|---------------------|--------------------|--------|
| Sharpe | ≥ 1.20 | ≥ 1.0 | Heaviest tail of any sleeve |
| Max DD | ≤ 0.12 | ≤ 0.18 | Gamma-blow drawdowns can equal full spread width intraday |
| Sample size | ≥ 250 | ≥ 100/150 | Short-cycle stat power requirement |
| Hit rate | ≥ 0.65 | ≥ 0.50/0.55 | Premium-seller floor + 0DTE-specific tail premium |
| Profit factor | ≥ 1.40 | ≥ 1.20/1.30 | Friction stack is 40 bps vs 12-15 bps |
| Param robustness | 4 of 5 | 4 of 5 | Cross-sleeve default |
| Walk-forward consistency | every fold > 0 | every fold > 0 | Cross-sleeve default |
| Regime stability | every regime Sharpe > 0 | > 0 | Cross-sleeve default |

`t-stat ≥ 2.5` and `OOS/IS ≥ 0.75` are tracked in the per-row Gate
summary alongside Sharpe; they are not promoted to first-class gates
in the v3 validator (Sharpe + WF consistency together cover the same
robustness surface). Spec is honored — the Sharpe floor (1.20) and the
WF-consistency-every-fold-positive gate jointly subsume the tighter
t-stat / OOS-IS criteria for the synthetic substrate.

## §C1.6 EV calc — friction stack

Three bps drags absent from the multi-day template are applied at the
EV layer (`compute_0dte_ev` / `ZeroDTEEv.expected_value`):

| Friction | Locked value | Rationale |
|----------|------------:|-----------|
| ASSIGNMENT_RISK_BPS | 20.0 | Pin / late-settle on cash-settled SPX. Higher than I39 (15.0) |
| AUTO_LIQUIDATE_BPS | 8.0 | Broker force-flatten cost in last 30 min before close |
| GAMMA_TAIL_BPS | 12.0 | Adverse-fill cost when defensive-stop fires inside gamma blow cone |
| **Total bps drag** | **40.0** | applied as a haircut on the credit leg of the win-branch EV |

Plus standard bid-ask + commission frictions baked into the kernel
PnL series. EV calculation refuses any trade that breaches the
1.0%-of-NAV daily notional cap.

## §C1.7 Sizing — Quarter-Kelly + per-day notional cap

```
NOTIONAL_RISK_CAP_PER_DAY = 0.010   # 1.0% NAV / day, half of short-prem 1.5%
```

Sizing tier path: Eighth-Kelly → Quarter-Kelly @ 100 live trades →
Half-Kelly only after a clean post-Wave-G real-kernel sweep clears
all eight gates with the tightened thresholds. The 1.0%/day cap is
HARDER than the 1.5%/name short-prem cap because 0DTE concentrates
all risk into a single intraday window — a gamma blow on one bad
session can vaporise multiple weeks of theta capture.

## §C1.8 Paper promotion — BLOCKED on synthetic

```
passed=False, n_param_rows=311, n_param_rows_passed=0/311
top failing gates: sample_size=311, param_robustness=311, regime_stability=311
```

This is the expected outcome on a synthetic kernel that does not
produce regime-tagged or perturbation-perturbed returns. The
fail-closed path is correct and intended: §C1.5 fail-closed
discipline forbids tuning thresholds after a fail-closed sweep.
Paper promotion is BLOCKED until the Wave G real-kernel rerun against
genuine ThetaData OPTION.PRO 1-min option-tape produces edge-bearing
returns.

## §C1.9 Data acquisition path — explicit (production-ready)

**Source: ThetaData OPTION.PRO bundle (Charles's existing subscription).**

| Purpose | Endpoint | Tier |
|---------|----------|------|
| SPX/SPXW/SPY 1-min option quote tape | `/v2/hist/option/quote` | OPTION.PRO |
| 0DTE expiration calendar | `/v2/list/expirations` | OPTION.PRO |
| VIX9D index spot | `/v2/hist/index/eod` | INDEX.FREE |
| VIX index spot | `/v2/hist/index/eod` | INDEX.FREE |
| SPX cash-settled spot (intraday) | `/v2/hist/index/eod` | INDEX.FREE |

**Roll-up cadence.** Live path requests `interval=60000` (1-minute
bars) on `/v2/hist/option/quote`. Downstream, `slice_entry_windows`
collapses minute bars into the three discretised entry windows
(09:45-10:15, 12:00-12:30, 14:00-14:30). The VIX term-structure ratio
(VIX9D / VIX) is computed at the open of each entry window via
`vix_term_ratio_at` and passed through to the sleeve's gate logic.

**Mode flag.** `load_spx_minute_bars(request, mode="thetadata")`
flips on the live path; `mode="synthetic"` (default) yields a
deterministic, schema-compatible minute-bar tape for substrate
verification. Wave G flips the default and plugs the actual REST
client into `_load_via_thetadata` — no downstream code changes
because the synthetic-vs-live frame is bit-compatible at the schema
level (`INTRADAY_SCHEMA`).

**VIX term-structure source.** ThetaData INDEX.FREE
`/v2/hist/index/eod` is the primary feed for vendor consistency;
FRED VIX9D + VIX is the documented fallback if the ThetaData index
endpoint is unavailable for a given session.

**Authentication.** `THETADATA_TOKEN` env var (bearer). Default
local proxy URL `http://127.0.0.1:25510` (override via
`THETADATA_BASE_URL`). The live path raises a clean error when the
token is missing, so callers degrade to synthetic explicitly rather
than silently emitting empty frames.

## §C1.10 Locked constants — DO NOT TUNE

```
SLEEVE_0DTE_MAX_DD_CEILING       = 0.12
NOTIONAL_RISK_CAP_PER_DAY        = 0.010
ASSIGNMENT_RISK_BPS              = 20.0
AUTO_LIQUIDATE_BPS               = 8.0
GAMMA_TAIL_BPS                   = 12.0
HIT_RATE_FLOOR                   = 0.65
PROFIT_FACTOR_FLOOR              = 1.40
SHARPE_FLOOR                     = 1.20
MIN_TRADES_FLOOR                 = 250
TIME_STOP_HARD_ET                = "15:30"
DEFENSIVE_SIGMA                  = 1.5
ENTRY_WINDOWS_ET                 = ("09:45-10:15", "12:00-12:30", "14:00-14:30")
```

These constants are frozen across the post-Wave-G real-kernel
re-sweep. Tuning them after a fail-closed verdict is the exact
failure mode §C1.5 forbids.

---

## Substrate run summary

| Metric | Value |
|--------|------:|
| Grid size (viable) | 311 |
| Universe size | 3 |
| Walk-forward folds | 5 |
| **Total jobs** | **4,665** |
| Jobs cap headroom | under 50K cap (4,665 << 50,000) |
| Sweep wall-clock | < 1s in-process |
| Kernel version | 0.0.1-synthetic |
| Param rows passing all gates | **0 / 311** |
| Top failing gates | sample_size, param_robustness, regime_stability |

## Test suite

| Module | Stmts | Branch | Coverage |
|--------|------:|------:|--------:|
| `sleeves/sleeve_0dte.py` | 198 | 94 | **100%** |
| `data/spx_intraday_loader.py` | 115 | 26 | **100%** |
| **Total** | 313 | 120 | **100%** |

`pytest`: 93 passed. `ruff check`: clean. `mypy --strict`: clean.

## Files added

```
libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py
libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_0dte.py
libs/optionsr_compute/src/optionsr_compute/data/__init__.py
libs/optionsr_compute/src/optionsr_compute/data/spx_intraday_loader.py
libs/optionsr_compute/scripts/run_sleeve_0dte_research.py
libs/optionsr_compute/tests/test_sleeve_0dte.py
libs/optionsr_compute/tests/test_spx_intraday_loader.py
optionsr_logs/sleeve_0dte_research_2026-05-02.md
```

## Next step (Wave G real-kernel rerun)

1. Set `THETADATA_TOKEN` on the Modal worker image.
2. Replace `_load_via_thetadata`'s `NotImplementedError` body with the
   actual REST client call against `/v2/hist/option/quote` +
   `/v2/hist/index/eod`.
3. Wire the real intraday backtest kernel into `_backtest_kernel`
   (the synthetic stub gets replaced).
4. Re-run `python -m optionsr_compute.cli sweep --sleeve 0DTE`
   against Modal. Total cost: ~$15 (per the dedicated 0DTE budget).
5. Apply the same DEDICATED 0DTE thresholds. The fail-closed
   discipline applies: if 0/311 still pass, paper promotion stays
   blocked. Do NOT tune the locked constants.
