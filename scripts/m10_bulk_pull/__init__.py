"""M10 bulk historical data pull.

Operator-driven, idempotent backfill of the OptionsR universe from ThetaData
(option chains + greeks) and Massive (equities + fundamentals) into local
parquet, then synced nightly to S3.

Run via ``python -m scripts.m10_bulk_pull.orchestrator``. See README.md.
"""
