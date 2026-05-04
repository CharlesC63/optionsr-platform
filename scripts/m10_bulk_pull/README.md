# M10 — Bulk historical data pull

Operator runbook for the 10-year backfill of OptionsR's universe (41
underlyings) from ThetaData (option chains + greeks) and Massive
(equities + fundamentals).

This is a **human-in-the-loop** procedure. Theta Terminal runs locally on
the operator's Mac; the pull writes to `~/optionsr-data/` and a nightly
cron syncs the tree to S3.

## 1. Prereqs

- AWS credentials profile `optionsr` configured in `~/.aws/credentials`
  with read access to Secrets Manager and write to the data bucket.
- Java 17+ on the Mac (`brew install --cask temurin`).
- The 5 `optionsr/prod/*` secrets already provisioned via Terraform.
- The S3 bucket `optionsr-thetadata-569016464204-us-east-1` provisioned
  via `infra/environments/prod/data_storage.tf`.

## 2. Provision the S3 bucket

    cd infra/environments/prod
    terraform plan -out=m10.plan
    terraform apply m10.plan

The plan should show six resources for the bucket (bucket, encryption,
versioning, public-access-block, lifecycle, intelligent-tiering) plus
two outputs.

## 3. Start Theta Terminal v3 on the Mac

Download `ThetaTerminalv3.jar` from `thetadata.net` if you don't already
have it. Pull credentials out of Secrets Manager and start the terminal:

    aws --profile optionsr secretsmanager get-secret-value \
        --secret-id optionsr/prod/thetadata/token \
        --query SecretString --output text \
        | jq -r '"username=\(.username) password=\(.password)"'

Then in a long-running shell (tmux / iTerm tab):

    java -jar ~/Downloads/ThetaTerminalv3.jar <username> <password>

The terminal listens on `127.0.0.1:25510`. Verify with:

    curl -s http://127.0.0.1:25510/v2/list/expirations?root=SPY | head

## 4. Configure local env

    cd scripts/m10_bulk_pull
    cp config.example.env .env
    # edit .env: paste MASSIVE_API_KEY
    set -a && source .env && set +a
    pip install -r requirements.txt

## 5. Dry-run the plan

    python -m scripts.m10_bulk_pull.orchestrator --dry-run

This prints the unit-of-work matrix without touching the network.

## 6. Run the pull

Full backfill (resumable; safe to re-run):

    python -m scripts.m10_bulk_pull.orchestrator \
        --start-year 2016 --end-year 2026 --workers 4 --resume

Top-5 intraday option quotes are opt-in (large; budget extra hours):

    python -m scripts.m10_bulk_pull.orchestrator \
        --start-year 2022 --end-year 2026 --workers 2 \
        --include-intraday --skip-massive --resume

If the process is interrupted, just re-run with `--resume` — every unit
is tracked in `~/optionsr-data/_meta/pull_state.sqlite`.

## 7. Validate

    python -m scripts.m10_bulk_pull.data_quality --years 2016 2017 2018 2019 2020 2021 2022 2023 2024 2025 2026

Open the report:

    open ~/optionsr-data/_meta/data_quality_report.html

The orchestrator exits non-zero if any unit failed. The DQ tool exits
non-zero if any (ticker, year) row check fails.

## 8. Enable nightly S3 sync

    bash scripts/m10_bulk_pull/install_cron.sh

This installs a `0 3 * * *` cron (3am local) that runs `s3_sync.sh` and
appends to `~/optionsr-data/_meta/cron.log`.

## 9. One-off sync

    bash scripts/m10_bulk_pull/s3_sync.sh
    tail -n 50 ~/optionsr-data/_meta/sync.log

## Status glyphs

| glyph | meaning   |
|-------|-----------|
| ○     | pending   |
| ◐     | running   |
| ✓     | completed |
| x     | failed    |

## Troubleshooting

- **"thetadata secret is not valid JSON"** — the secret value must be
  `{"username":"...","password":"..."}`. Re-write with
  `aws secretsmanager put-secret-value --secret-id optionsr/prod/thetadata/token --secret-string '{"username":"u","password":"p"}'`.
- **Terminal returns 503 in batches** — the local queue is saturated.
  Drop `--workers` to 2 and re-run with `--resume`.
- **Massive 429** — the SDK retries up to 5 times with exponential
  backoff. If you keep hitting it, check the Massive dashboard for plan
  caps and stagger the run.
- **`ImportError: pyarrow`** — `pip install -r requirements.txt`.
