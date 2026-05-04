# ThetaData Full Bulk-Pull Runbook — Gate 5 unblock (Charles, Mac)

This runbook is the human-in-loop checkpoint that seeds the S3 ThetaData cache
with the historical chains the 11-sleeve real-data sweep needs to evaluate
Section 10 Gates 1-5 of the master plan. It supersedes
`docs/thetadata_smoke_pull_runbook.md` (SPY+QQQ 2024 only) by extending coverage
across all sleeve universes in six sequenced waves. Charles executes this on
the Mac running Theta Terminal; the autonomous team holds M11 (real-data sweep)
until Charles signals the cache is green.

## 1. Symbol-universe / date matrix (per sleeve)

The 11 shipped sleeves resolve through `_resolve_sleeve_runner(<id>)` to the
`agents/hypothesis/src/optionsr_hypothesis/sleeves/sleeve_<id>.py` modules. None
of the runners hard-code an authoritative production universe; the smoke runners
in `libs/optionsr_compute/scripts/sleeve_*_real_smoke.py` all use the SPY+QQQ
two-name fixture (the 0DTE smoke uses SPX). The configs that do exist
(`configs/sleeves/sleeve_A.yaml`, `sleeve_B3.yaml`) point at
`configs/universe/spec_target.yaml` — a 100-200-name top-decile-options-liquidity
universe locked 2026-05-01 — which is rebuilt weekly from Massive + Unusual
Whales and is not yet materialised. For Gate 5 unblock we cache a
30-name mega-cap proxy of `spec_target` plus the SPX/SPXW chain for 0DTE.

Sleeve-by-sleeve mapping:

| Sleeve | Strategy | Universe (this pull) | Datasets needed | Date range | Notes |
|---|---|---|---|---|---|
| A | Trend continuation, long calls | 30 mega-caps | bars, options_chains, eod_greeks | 2018-01-01 → 2026-04-30 | DTE band 21-45 / 30-45 (sleeve_a `DTE_BANDS`); 200d slope demands ≥1y warmup |
| A2 | Trend-pullback long | 30 mega-caps | bars, options_chains, eod_greeks | 2018-01-01 → 2026-04-30 | Same DTE band / lookback profile as A |
| B1 | Dip-buy in uptrend | 30 mega-caps | bars, options_chains, eod_greeks | 2018-01-01 → 2026-04-30 | DTE 21-45; 252-day percentile lookback for the pullback gate |
| B3 | Capitulation reversal | 30 mega-caps | bars, options_chains, eod_greeks | 2018-01-01 → 2026-04-30 | Lookbacks [10,20,40,60,120]; structure DTE 14-30; IV-rank gate 252d |
| B4 | Post-capitulation rebound fade | 30 mega-caps | bars, options_chains, eod_greeks | 2018-01-01 → 2026-04-30 | Lookbacks [10,20,40,60]; put-debit-spread DTE 21-30 |
| MR | Pure mean reversion | 30 mega-caps | bars, options_chains, eod_greeks | 2018-01-01 → 2026-04-30 | RSI-driven credit spreads / iron condor; 21 / 14 DTE |
| QB | Quick bearish mean reversion | 30 mega-caps | bars, options_chains, eod_greeks | 2018-01-01 → 2026-04-30 | Lookbacks [2,5,10,20]; descending EMA gate; short tenor |
| M | Multi-timeframe TSMOM | 30 mega-caps | bars, options_chains, eod_greeks | 2018-01-01 → 2026-04-30 | Lookbacks [10,20,60,120,252]; 252-day macro context |
| I39 | 39-minute intraday (daily-bar proxy in real kernel) | SPY, QQQ, IWM | bars, options_chains, eod_greeks | 2022-01-01 → 2026-04-30 | Runner walks daily bars; intraday minute bars are a follow-up (driver gap, see §3 note) |
| I78 | 78-minute intraday (daily-bar proxy) | SPY, QQQ, IWM | bars, options_chains, eod_greeks | 2022-01-01 → 2026-04-30 | Same as I39 |
| 0DTE | SPX same-day-expiry premium / directional | SPX, SPXW | bars, options_chains, eod_greeks | 2022-01-01 → 2026-04-30 | 0DTE listed daily across the week from 2022 (M/W/F earlier) |

The 30-name mega-cap proxy (used by all daily-bar / EOD-chain sleeves):

```
SPY, QQQ, IWM,
AAPL, MSFT, NVDA, GOOGL, AMZN, META, TSLA, AMD, AVGO,
JPM, BAC,
XOM, CVX,
JNJ, UNH,
V, MA,
HD, WMT, COST,
NFLX, ORCL, CRM, ADBE,
PEP, KO, MCD
```

If a future sweep needs the full 100-200-name `spec_target`, the same driver
re-runs against the expanded list; the manifest dedups completed partitions so
incremental expansion is free of re-pull cost.

## 2. Pre-flight

1. Theta Terminal v3 alive at `127.0.0.1:25503` with `Subscriptions: Stock: FREE
   Options: PRO Index: FREE Rate: FREE` and `Max concurrent requests: 8` in the
   startup banner.

   ```bash
   curl -s "http://127.0.0.1:25503/v3/calendar/today" | head
   ```

   200 + small CSV body = good. If not, start it with
   `zsh ~/.theta_terminal/start_theta.sh`.

2. AWS profile `optionsr` works against
   `s3://optionsr-research-artifacts/`:

   ```bash
   aws --profile optionsr s3 ls s3://optionsr-research-artifacts/ | head
   ```

3. Workspace synced to integration head:

   ```bash
   cd ~/workspace/optionsr-platform        # adjust to local path
   git fetch origin
   git checkout feat/real-kernel-s3-cache
   git pull --ff-only origin feat/real-kernel-s3-cache
   uv sync
   ```

   The branch HEAD is advancing while M15 (Risk Agent audit) runs in parallel —
   re-`pull` if the pull spans multiple sessions. The bulk driver itself
   (`libs/optionsr_data/src/optionsr_data/thetadata_to_s3.py`, 689 LOC) is
   stable and does not depend on the M15 changes.

4. Free disk: at least 50 GB on the partition holding `~/.theta_terminal`. The
   Terminal caches request payloads while a pull runs. Estimated S3 footprint
   is ~40-60 GB; local disk is throwaway.

5. Network and power:
   - Wired ethernet or strong wifi.
   - Mac plugged in.
   - Sleep snoozed for the duration of each wave:
     ```bash
     caffeinate -dimsu &
     # ...run a wave...
     pkill caffeinate
     ```

## 3. Time / cost estimate

ThetaData Options=PROFESSIONAL is flat-rate; there is no per-call charge.
Wall-clock dominates. With max 8 concurrent at the Terminal, the driver default
of `--concurrency 4` keeps headroom for the live scanner if Charles needs it.
Per-partition latency varies widely: bars are ~0.3-1s, EOD chains are 1-3s,
EOD greeks are 2-5s on dense names.

Partition arithmetic (months × symbols × datasets):

- 30 names × 100 months × 3 datasets = 9,000 partitions for the daily-bar
  sleeves (Waves 2-4).
- 3 names × 52 months × 3 datasets = 468 partitions for I39/I78 (Wave 5).
- 2 SPX symbols × 52 months × 3 datasets = 312 partitions for 0DTE (Wave 6).

Total ≈ 9,800 partitions. At a blended ~1.5s/partition under `--concurrency 4`
that is ~3,700 seconds of pure HTTP wall-clock per wave-equivalent, but the
options chain partitions are the long pole and can stretch 10-30× that depending
on chain depth on each name.

Wave plan:

| Wave | Scope | Datasets | Approx wall-clock | Purpose |
|---|---|---|---|---|
| 1 | 5 names, 2024 | bars, options_chains, eod_greeks | 30-60 min | Pipeline validation |
| 2 | 30 names, 2018-01 → 2026-04 | bars | 1-2 hr | Underlying daily bars for all daily-bar sleeves |
| 3 | 30 names, 2018-01 → 2026-04 | options_chains | 8-16 hr | Long pole — full EOD chain history |
| 4 | 30 names, 2020-01 → 2026-04 | eod_greeks | 6-12 hr | Greeks (shorter window — pre-2020 greeks coverage is thin and most sleeves only use them post-COVID regime) |
| 5 | SPY, QQQ, IWM, 2022-01 → 2026-04 | bars, options_chains, eod_greeks | 1-2 hr | I39 / I78 daily-bar proxy + chains |
| 6 | SPX, SPXW, 2022-01 → 2026-04 | bars, options_chains, eod_greeks | 2-4 hr | 0DTE chains |

Total realistic wall-clock budget: **18-36 hours** spread across as many
sittings as Charles wants. The driver is fully resumable; aborting and resuming
loses zero progress.

**Intraday-bars gap (acknowledged, not blocking):** the driver's bars endpoint
is `/stock/history/eod` (daily). The I39 and I78 runners ship as a daily-bar
proxy of the intraday signal (per their docstrings — "walks underlying daily
bars and executes a daily-bar proxy of the locked Sleeve I39"), so daily bars
plus EOD chains are sufficient for the Gate-5 sweep on these two sleeves.
True intraday minute bars are a follow-up (M-future) that will require a
`thetadata_to_s3.py` extension for `/stock/history/ohlc` with an `ivl` param.
Charles does not need to do anything intraday-specific in this runbook.

## 4. Wave commands (copy-paste ready)

All commands run from the workspace root (`cd ~/workspace/optionsr-platform`).
Prefix every wave with `caffeinate -dimsu &` and end with `pkill caffeinate`.

### Wave 1 — pipeline validation (5 names, 2024)

```bash
caffeinate -dimsu &
AWS_PROFILE=optionsr uv run python -m optionsr_data.thetadata_to_s3 \
    --symbols SPY,QQQ,IWM,AAPL,MSFT \
    --start 2024-01-01 \
    --end 2024-12-31 \
    --datasets bars,options_chains,eod_greeks \
    --concurrency 4
pkill caffeinate
```

Expect ~5 × 12 × 3 = 180 partitions. The CLI prints a JSON `PullStats` blob on
exit; `errors` should be empty. If it is, proceed to Wave 2.

### Wave 2 — daily bars, full universe, full date range

```bash
caffeinate -dimsu &
AWS_PROFILE=optionsr uv run python -m optionsr_data.thetadata_to_s3 \
    --symbols SPY,QQQ,IWM,AAPL,MSFT,NVDA,GOOGL,AMZN,META,TSLA,AMD,AVGO,JPM,BAC,XOM,CVX,JNJ,UNH,V,MA,HD,WMT,COST,NFLX,ORCL,CRM,ADBE,PEP,KO,MCD \
    --start 2018-01-01 \
    --end 2026-04-30 \
    --datasets bars \
    --concurrency 4
pkill caffeinate
```

Expect ~30 × 100 = 3,000 partitions. This is the fast pole.

### Wave 3 — options chains, full universe, full date range

```bash
caffeinate -dimsu &
AWS_PROFILE=optionsr uv run python -m optionsr_data.thetadata_to_s3 \
    --symbols SPY,QQQ,IWM,AAPL,MSFT,NVDA,GOOGL,AMZN,META,TSLA,AMD,AVGO,JPM,BAC,XOM,CVX,JNJ,UNH,V,MA,HD,WMT,COST,NFLX,ORCL,CRM,ADBE,PEP,KO,MCD \
    --start 2018-01-01 \
    --end 2026-04-30 \
    --datasets options_chains \
    --concurrency 4
pkill caffeinate
```

Expect ~3,000 partitions. This is the long pole — dense chains on
SPY/QQQ/AAPL/NVDA/TSLA dominate. If the run looks like it will overrun a
sitting, Ctrl-C is safe; re-run the same command later and the manifest skips
completed partitions.

### Wave 4 — EOD greeks, full universe, 2020-01 → 2026-04

```bash
caffeinate -dimsu &
AWS_PROFILE=optionsr uv run python -m optionsr_data.thetadata_to_s3 \
    --symbols SPY,QQQ,IWM,AAPL,MSFT,NVDA,GOOGL,AMZN,META,TSLA,AMD,AVGO,JPM,BAC,XOM,CVX,JNJ,UNH,V,MA,HD,WMT,COST,NFLX,ORCL,CRM,ADBE,PEP,KO,MCD \
    --start 2020-01-01 \
    --end 2026-04-30 \
    --datasets eod_greeks \
    --concurrency 4
pkill caffeinate
```

Expect ~30 × 76 = 2,280 partitions. Greeks are the slowest per-partition.

### Wave 5 — intraday-proxy chains for I39 / I78 (SPY, QQQ, IWM)

```bash
caffeinate -dimsu &
AWS_PROFILE=optionsr uv run python -m optionsr_data.thetadata_to_s3 \
    --symbols SPY,QQQ,IWM \
    --start 2022-01-01 \
    --end 2026-04-30 \
    --datasets bars,options_chains,eod_greeks \
    --concurrency 4
pkill caffeinate
```

The bars and chains for SPY+QQQ in 2022-2024 are already populated by Waves
2/3 and the smoke pull; the manifest dedups, so this wave only fills the IWM
gap and any post-Wave-2 months. Net new partitions: ~150-200.

### Wave 6 — 0DTE SPX / SPXW chains

```bash
caffeinate -dimsu &
AWS_PROFILE=optionsr uv run python -m optionsr_data.thetadata_to_s3 \
    --symbols SPX,SPXW \
    --start 2022-01-01 \
    --end 2026-04-30 \
    --datasets bars,options_chains,eod_greeks \
    --concurrency 4
pkill caffeinate
```

Expect ~2 × 52 × 3 ≈ 312 partitions. The driver hits the same `/stock/history/eod`
and `/option/history/eod` endpoints; ThetaData routes SPX/SPXW correctly
under Index=FREE + Options=PRO.

## 5. Resume / restart protocol

The driver is fully resumable. The contract:

- The manifest at `s3://optionsr-research-artifacts/thetadata-cache/v1/manifest.json`
  records every completed `(symbol, dataset, year, month)` partition with a
  SHA256 of the parquet body.
- Re-running the same command reads the manifest first; any partition already
  present is logged as `partition.skip` and not refetched.
- A hard crash leaves `.in-progress` sentinels at the partition prefix; the next
  run treats these as not-yet-written and re-fetches. The sentinel is deleted
  on success.
- HTTP 472 (no data for the partition window — common on holidays-only months
  or pre-listing dates) is recorded as a zero-row partition and not retried.

Resume after Ctrl-C: re-run the exact same command. No flag changes needed.

If a wave's universe changes mid-pull (e.g. Charles wants to add or drop a
ticker), re-run with the new symbol list. Already-cached symbols are skipped;
only the new symbols pull. There is no need to clear the manifest.

## 6. Validation after each wave

After each wave completes (and at any checkpoint), run:

```bash
# Manifest size — should grow monotonically across waves.
aws --profile optionsr s3 cp \
    s3://optionsr-research-artifacts/thetadata-cache/v1/manifest.json - \
  | jq '.entries | length'

# Spot-check a populated partition (Wave 3 example).
aws --profile optionsr s3 ls \
    s3://optionsr-research-artifacts/thetadata-cache/v1/options_chains/symbol=SPY/year=2024/month=06/

# Read a partition with python to confirm schema and row count.
uv run python - <<'PY'
import pandas as pd, s3fs
fs = s3fs.S3FileSystem(profile="optionsr")
key = "s3://optionsr-research-artifacts/thetadata-cache/v1/options_chains/symbol=SPY/year=2024/month=06/data.parquet"
df = pd.read_parquet(key, filesystem=fs)
print(df.head())
print(f"rows={len(df)} cols={list(df.columns)}")
PY
```

Wave-specific expectations:

- Wave 1: `entries` ≥ 180 (180 from this pull; more if smoke or prior pulls
  left partitions in place — that is correct).
- Wave 2: `entries` ≥ 3,180.
- Wave 3: `entries` ≥ 6,180.
- Wave 4: `entries` ≥ 8,460.
- Wave 5: `entries` ≥ 8,610 (most partitions overlap Waves 2-4).
- Wave 6: `entries` ≥ 8,920.

The exact number is order-of-magnitude only; what matters is that the count
grows monotonically and `errors` in the JSON `PullStats` blob stays empty for
each wave. If `errors` is non-empty, copy the list into the M10 thread before
moving on — those partitions need triage before the M11 sweep can use them.

## 7. Green-light to fire M11

When all six waves have run and the manifest count clears the Wave-6 floor,
Charles posts a green signal in the OptionsR thread (or comments on the merged
M10 PR). The autonomous team treats that signal as the M11 trigger and kicks
off the 11-sleeve real-data sweep against
`s3://optionsr-research-artifacts/thetadata-cache/v1/`. The sweep evaluates
master plan §10 Gates 1-5; sleeves that pass advance to the Phase 6.5 paper
trade ramp, sleeves that fail get marked for hypothesis revision.

M10 is the human gate. M11 starts only after M10 reports green.

## 8. Rollback / abort protocol

- **Hard abort during a pull**: Ctrl-C. The current in-flight partition is
  left with an `.in-progress` sentinel; everything completed so far is in the
  manifest. Re-run the same command later to resume.
- **Cost runaway**: ThetaData Options=PROFESSIONAL is flat-rate, so the only
  variable cost is wall-clock + Mac uptime. There is no API-call meter to blow
  through.
- **AWS S3 cost** (negligible): PUTs at ≈ $0.005 / 1,000, GETs at
  ≈ $0.0004 / 1,000, storage at ≈ $0.023 / GB-month. ~9,800 partitions × ~5 MB
  ≈ 49 GB of storage ≈ ~$1.13 / month; ~$0.05 of PUTs total over the full pull.
- **Wrong universe discovered mid-pull**: Ctrl-C, edit the symbol list in the
  next wave command, re-run. The manifest dedups completed partitions, so a
  symbol-list expansion only pulls the new symbols and re-running with a
  shrunk list is a no-op.
- **Manifest corruption** (extremely unlikely — manifest is written
  staging-then-copy with SSE-AES256 and SHA256): the cache prefix is rebuildable
  from the per-partition parquet keys with a `boto3 list_objects_v2` walk. Do
  not delete the manifest unless the M10 thread explicitly approves.

## 9. Coordination with M11

After Charles signals green:

1. The autonomous team triggers M11 — the 11-sleeve sweep against
   `s3://optionsr-research-artifacts/thetadata-cache/v1/`.
2. Each sleeve runs walk-forward + CPCV against the real chains via the
   `kernel_mode="real"` path (modal kernel resolves the runner via
   `_resolve_sleeve_runner`).
3. Per-sleeve results are tallied against master plan §10 Gates 1-5. Each
   sleeve emits the kernel result contract: `symbol, sleeve, fold_start,
   fold_end, params, n_trades, sharpe, hit_rate, pnl, max_dd, profit_factor,
   t_stat, bid_ask_cost, commission_cost, total_fees, kernel_version`.
4. Sleeves that fail get marked for hypothesis revision; sleeves that pass
   advance to the Phase 6.5 paper-trade ramp.

The runbook stops at the green signal; M11 owns everything downstream.
