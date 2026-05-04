# ThetaData → S3 Smoke Pull Runbook (Charles, manual one-off)

This runbook is for Charles to execute on the Mac that runs Theta Terminal.
It seeds the S3 ThetaData cache with SPY + QQQ data for 2024 so the
real-kernel pipeline can be exercised against live-quality data.

## Pre-flight checklist

1. Theta Terminal v3 is up:

   ```bash
   curl -s "http://127.0.0.1:25503/v3/calendar/today"
   ```

   A 200 with a small CSV body means the Terminal is alive. If not,
   start it:

   ```bash
   zsh ~/.theta_terminal/start_theta.sh
   ```

   Confirm the startup banner shows `Subscriptions: Stock: FREE Options: PRO Index: FREE Rate: FREE`
   and `Max concurrent requests: 8`.

2. AWS profile `optionsr` works:

   ```bash
   aws --profile optionsr s3 ls s3://optionsr-research-artifacts/ | head
   ```

3. The optionsr workspace is synced to the latest `main`:

   ```bash
   cd ~/workspace/optionsr-platform   # adjust to local path
   git pull --ff-only origin main
   uv sync
   ```

## One-shot pull (the smoke target)

From the workspace root:

```bash
AWS_PROFILE=optionsr uv run python -m optionsr_data.thetadata_to_s3 \
    --symbols SPY,QQQ \
    --start 2024-01-01 \
    --end 2024-12-31 \
    --datasets bars,options_chains,eod_greeks \
    --concurrency 4
```

Expect ~24 partitions per dataset (12 months × 2 symbols), ~72 partitions
total. Wall-clock estimate: 30-90 minutes depending on Theta Terminal
load. The driver is resumable — re-running the same command picks up
where it left off without re-pulling completed partitions.

The CLI prints a JSON stats blob on completion:

```json
{
  "partitions_written": 72,
  "partitions_skipped": 0,
  "rows_written": 850000,
  "bytes_written": 95000000,
  "errors": []
}
```

## Verification

```bash
aws --profile optionsr s3 ls s3://optionsr-research-artifacts/thetadata-cache/v1/manifest.json
aws --profile optionsr s3 cp s3://optionsr-research-artifacts/thetadata-cache/v1/manifest.json - | jq '.entries | length'
```

Expect `entries` ≥ 72 (more if previous pulls left other partitions in
place — that's expected; the manifest is append-or-replace per
`(symbol, dataset, year, month)`).

Spot-check a partition:

```bash
aws --profile optionsr s3 cp \
    s3://optionsr-research-artifacts/thetadata-cache/v1/bars/symbol=SPY/year=2024/month=01/data.parquet - \
  | python - <<'PY'
import sys, pyarrow.parquet as pq, io
df = pq.read_table(io.BytesIO(sys.stdin.buffer.read())).to_pandas()
print(df.head())
print(df.dtypes)
print("rows:", len(df))
PY
```

## Once the pull is done

Notify the OptionsR thread (or comment on PR #4) so the post-merge
real-kernel re-sweep can be kicked off. The smoke test in this PR runs
against a synthetic fixture; production work waits on this real cache.

## Troubleshooting

* **HTTP 472 from Theta** — the date range had no data for that
  partition. The driver records the manifest entry with `row_count=0`
  and moves on; no action needed.
* **HTTP 429** — the driver honours `Retry-After` and backs off
  automatically. If 429s persist, drop `--concurrency` to 2.
* **`AccessDenied` from S3** — confirm `AWS_PROFILE=optionsr` and that
  the profile has `s3:PutObject` on the bucket.
* **Crashed mid-pull** — re-run the same command. The
  `.in-progress` markers are cleaned up by the next successful run; the
  manifest skips completed partitions automatically.
