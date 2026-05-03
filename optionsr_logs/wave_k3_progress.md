# Wave K3 progress -- per-sleeve real ``run_one_fold``

Wave K3 walks each sleeve from the placeholder fallback in
``modal_runner._default_run_one_fold`` to a sleeve-specific real
runner under ``optionsr_hypothesis.sleeves.sleeve_{token}``. The
kernel resolver tries ``sleeve_{candidate}`` first, then
``{candidate}``, then the placeholder, so the live scanner module at
``sleeves.{candidate}`` stays untouched.

Each entry below records the sleeve token, branch, kernel-version
constant, line counts, test counts, coverage, and the variant grid
exercised by the sleeve-specific smoke driver.

## I39 -- 39-Minute Intraday (2026-05-03)

* Branch: ``feat/sleeve-i39-real-runner`` (off ``feat/real-kernel-s3-cache``).
* Kernel version: ``1.0.0-real``.
* Module: ``agents/hypothesis/src/optionsr_hypothesis/sleeves/sleeve_i39.py``
  (~700 lines).
* Tests: ``agents/hypothesis/tests/sleeves/test_sleeve_i39.py``
  (138 tests, 97 percent line+branch coverage, ruff clean,
  mypy strict clean on the source module).
* Smoke driver:
  ``libs/optionsr_compute/scripts/sleeve_i39_real_smoke.py`` --
  4-param-set x 2-symbol x 1-fold sweep against the seeded fixture
  cache at ``s3://optionsr-research-artifacts/fixtures/smoke_2026_05_03``.
* Variant grid (4 sets):
  * ``orb_bullish`` / ``any`` / ``any`` / dte 0 / atm
  * ``orb_bearish`` / ``negative_gex`` / ``down`` / dte 0 / atm
  * ``vwap_fade`` / ``positive_gex`` / ``flat`` / dte 0_1 / slight_otm
  * ``mid_session_continuation`` / ``any`` / ``up`` / dte 0_1 / deep_atm
* Daily-bar proxies for intraday triggers: ATR-scaled gap for ORB,
  typical-vs-VWAP sigma for VWAP fade, slope+body alignment for
  mid-session continuation.
* Quarter-Kelly proxy: ``DEFAULT_NOTIONAL_RISK_FRAC = 0.005`` (per
  I39 spec Section 2.3.6).
* Exit logic: time stop (``held_days >= dte_band[1] + 1``), max hold
  (``MAX_HOLD_DAYS = 3``), fixed-R target (``0.75 * ATR``), trailing
  stop (``1.5 * ATR``, side-aware for calls/puts), 50 percent
  premium stop, hard premium-zero.
* Result fields: full kernel contract including
  ``profit_factor``, ``t_stat``, ``bid_ask_cost``,
  ``commission_cost``, ``total_fees`` for the 8-gate validator.

## Pending sleeves

* A -- bear-scanner runner (placeholder).
* B1 -- Vol Carry runner.
* B3 -- Capitulation runner.
* B4 -- Compression-burst runner.
* MR -- Mean-Reversion runner.
* QB -- Quant-Beta runner.
* I78 -- 78-Minute Intraday runner.
