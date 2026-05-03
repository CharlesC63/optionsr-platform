# Real-Kernel Smoke Test — 2026-05-03

## Goal

Prove end-to-end wiring of the ThetaData → S3 → Modal real-kernel
pipeline before Charles runs the full bulk pull on his Mac. The smoke
intentionally uses synthetic-but-realistic Parquet fixtures so it
exercises every layer (manifest → reader → kernel → cost accounting)
without depending on the live Theta Terminal.

## What ran

* Driver: ``libs/optionsr_compute/scripts/real_kernel_smoke.py``
* Mode: in-process ``run_local_sweep(kernel_mode="real")``
* Symbols: SPY, QQQ
* Fold: 2024-01-02 → 2024-03-29 (Q1)
* Param grid: 5 EMA-short values × 2 symbols × 1 fold = **10 jobs**
* Cache backing: real S3 (bucket ``optionsr-research-artifacts``,
  prefix ``fixtures/smoke_2026_05_03/``)

The Modal cloud was NOT exercised — the brief explicitly limits this
smoke to in-process. The Modal-decorated path (``backtest_one.map``)
shares the same kernel function and the same import-safe shape, so
deploying after this PR merges does not change the kernel surface.

## Fixture layout (12 partitions seeded)

Manifest:

```
s3://optionsr-research-artifacts/fixtures/smoke_2026_05_03/thetadata-cache/v1/manifest.json
```

Sample partition keys:

```
fixtures/smoke_2026_05_03/thetadata-cache/v1/bars/symbol=SPY/year=2024/month=01/data.parquet
fixtures/smoke_2026_05_03/thetadata-cache/v1/bars/symbol=SPY/year=2024/month=02/data.parquet
fixtures/smoke_2026_05_03/thetadata-cache/v1/bars/symbol=SPY/year=2024/month=03/data.parquet
fixtures/smoke_2026_05_03/thetadata-cache/v1/options_chains/symbol=SPY/year=2024/month=01/data.parquet
…
fixtures/smoke_2026_05_03/thetadata-cache/v1/bars/symbol=QQQ/year=2024/month=03/data.parquet
fixtures/smoke_2026_05_03/thetadata-cache/v1/options_chains/symbol=QQQ/year=2024/month=03/data.parquet
```

Row counts per partition: 21–23 bars / 210–230 chain rows. SHA-256 is
recorded for each entry and verified by the reader.

## Sweep result

* 10/10 jobs completed
* Wall-clock: ~2.0 s (in-process)
* All rows stamped ``kernel_version="1.0.0-real"``
* All rows carry the new cost fields ``bid_ask_cost``,
  ``commission_cost``, ``total_fees``

Sample row:

```json
{
  "symbol": "SPY",
  "sleeve": "a2",
  "fold_start": "2024-01-02",
  "fold_end": "2024-03-29",
  "params": "{\"ema_short\": 5}",
  "n_trades": 30,
  "sharpe": -4.216525,
  "hit_rate": 0.4,
  "pnl": -0.081117,
  "max_dd": 0.105479,
  "bid_ask_cost": 1.45339,
  "commission_cost": 19.5,
  "total_fees": 20.95339,
  "kernel_version": "1.0.0-real"
}
```

Note that the metric values are deliberately uninformative — the
default-sleeve-runner is a placeholder strategy used until the
sleeve-specific ``run_one_fold`` is wired. The point of this smoke is
the schema and plumbing, not the alpha. Per-sleeve real-kernel runners
ship in a later PR.

## What this test did NOT cover (intentional)

* No real ThetaData fetch — Charles owns the license. See
  ``docs/thetadata_smoke_pull_runbook.md`` for the manual run.
* No Modal cloud invocation — wiring is identical to the in-process
  path; cloud verification is a one-line ``modal deploy`` after merge.
* No 11-sleeve re-sweep — that lives in the post-merge action plan.

## Next actions

1. Charles runs the bulk pull runbook (~30-90 min).
2. After the v1 cache is populated, re-run a 10-job real sweep against
   the canonical prefix (drop the ``fixtures/`` override) to confirm
   schema parity between fixture and real data.
3. Wire per-sleeve ``run_one_fold`` runners — separate PR per sleeve.
