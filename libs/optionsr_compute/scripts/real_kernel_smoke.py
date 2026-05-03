"""Tight smoke test for the real-kernel S3 → Modal pipeline.

Generates synthetic-but-realistic SPY + QQQ daily bars and an EOD chain
snapshot for 2024 Q1, uploads them to a ``fixtures/`` prefix on the
research artifacts bucket, then runs a 10-job in-process sweep against
Sleeve A2 with ``kernel_mode="real"``.

The point is to prove the wiring (manifest → partition → reader → kernel
→ result schema), not to produce a meaningful backtest. Real-data
correctness comes after Charles's bulk pull lands.
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import time
from pathlib import Path
from typing import Any

import boto3
import numpy as np
import pandas as pd
from optionsr_compute import data_loader

FIXTURE_PREFIX = "fixtures/smoke_2026_05_03"
BUCKET = "optionsr-research-artifacts"


def _df_to_parquet(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    df.to_parquet(buf, index=False, engine="pyarrow", compression="snappy")
    return buf.getvalue()


def _trading_dates(year: int, month: int) -> list[datetime.date]:
    """Naive trading-day enumerator: weekdays only, no holiday awareness."""

    import calendar

    last = calendar.monthrange(year, month)[1]
    out: list[datetime.date] = []
    for d in range(1, last + 1):
        date = datetime.date(year, month, d)
        if date.weekday() < 5:
            out.append(date)
    return out


def _synth_bars(symbol: str, year: int, month: int, seed: int) -> pd.DataFrame:
    dates = _trading_dates(year, month)
    rng = np.random.default_rng(seed)
    starting_price = {"SPY": 470.0, "QQQ": 400.0}.get(symbol, 100.0)
    drift = 0.0008
    vol = 0.012
    log_returns = rng.normal(drift, vol, size=len(dates))
    closes = starting_price * np.exp(np.cumsum(log_returns))
    highs = closes * (1.0 + np.abs(rng.normal(0.0, 0.004, size=len(dates))))
    lows = closes * (1.0 - np.abs(rng.normal(0.0, 0.004, size=len(dates))))
    opens = closes * (1.0 + rng.normal(0.0, 0.002, size=len(dates)))
    spreads = np.maximum(0.01, np.abs(rng.normal(0.05, 0.02, size=len(dates))))
    volumes = rng.integers(40_000_000, 90_000_000, size=len(dates))
    return pd.DataFrame(
        {
            "symbol": [symbol] * len(dates),
            "date": dates,
            "open": opens.astype(float),
            "high": highs.astype(float),
            "low": lows.astype(float),
            "close": closes.astype(float),
            "volume": volumes.astype(int),
            "adj_close": closes.astype(float),
            "bid": (closes - spreads / 2).astype(float),
            "ask": (closes + spreads / 2).astype(float),
            "count": rng.integers(50_000, 200_000, size=len(dates)).astype(int),
            "source": ["thetadata.v3.stock.history.eod"] * len(dates),
            "pulled_at": [pd.Timestamp.now(tz="UTC")] * len(dates),
        }
    )


def _synth_chains(
    symbol: str, year: int, month: int, seed: int
) -> pd.DataFrame:
    """Tiny EOD chain snapshot — one expiry per asof_date."""

    rng = np.random.default_rng(seed + 1000)
    dates = _trading_dates(year, month)
    rows: list[dict[str, Any]] = []
    base = {"SPY": 470.0, "QQQ": 400.0}.get(symbol, 100.0)
    for asof in dates:
        expiry = asof + datetime.timedelta(days=30)
        for strike_offset in (-10, -5, 0, 5, 10):
            for right in ("C", "P"):
                k = base + strike_offset
                rows.append(
                    {
                        "symbol": symbol,
                        "asof_date": asof,
                        "expiration": expiry,
                        "strike": float(k),
                        "right": right,
                        "bid": float(max(0.01, rng.uniform(0.5, 5.0))),
                        "ask": float(max(0.02, rng.uniform(0.6, 5.2))),
                        "last": float(rng.uniform(0.5, 5.0)),
                        "volume": int(rng.integers(0, 5000)),
                        "open_interest": int(rng.integers(0, 10000)),
                        "iv": float(rng.uniform(0.10, 0.35)),
                        "delta": float(rng.uniform(-1.0, 1.0)),
                        "gamma": float(rng.uniform(0.0, 0.05)),
                        "theta": float(rng.uniform(-0.10, 0.0)),
                        "vega": float(rng.uniform(0.0, 0.30)),
                        "underlying_price": float(base + rng.normal(0, 1.0)),
                        "source": "thetadata.v3.option.history.eod",
                    }
                )
    df = pd.DataFrame.from_records(rows)
    df["pulled_at"] = pd.Timestamp.now(tz="UTC")
    return df


def _seed_bucket(s3: Any) -> dict[str, Any]:
    """Seed the bucket and return a JSON-serialisable summary."""

    summary: dict[str, Any] = {
        "fixture_prefix": FIXTURE_PREFIX,
        "partitions": [],
    }
    manifest_entries: list[dict[str, Any]] = []
    for symbol_idx, symbol in enumerate(["SPY", "QQQ"]):
        for month in (1, 2, 3):
            bars = _synth_bars(symbol, 2024, month, seed=symbol_idx * 100 + month)
            chains = _synth_chains(
                symbol, 2024, month, seed=symbol_idx * 100 + month
            )

            for dataset, df in (("bars", bars), ("options_chains", chains)):
                body = _df_to_parquet(df)
                sha = hashlib.sha256(body).hexdigest()
                key = (
                    f"{FIXTURE_PREFIX}/thetadata-cache/v1/{dataset}/"
                    f"symbol={symbol}/year=2024/month={month:02d}/data.parquet"
                )
                s3.put_object(
                    Bucket=BUCKET,
                    Key=key,
                    Body=body,
                    ContentType="application/x-parquet",
                    ServerSideEncryption="AES256",
                )
                manifest_entries.append(
                    {
                        "symbol": symbol,
                        "dataset": dataset,
                        "year": 2024,
                        "month": month,
                        "row_count": len(df),
                        "sha256": sha,
                        "s3_key": key,
                        "written_at": datetime.datetime.now(
                            tz=datetime.UTC
                        ).isoformat(),
                        "kernel_version": "1.0.0-real",
                    }
                )
                summary["partitions"].append(
                    {
                        "s3_uri": f"s3://{BUCKET}/{key}",
                        "rows": len(df),
                        "sha256": sha[:16] + "…",
                    }
                )

    manifest_key = f"{FIXTURE_PREFIX}/thetadata-cache/v1/manifest.json"
    payload = {"schema_version": "v1", "entries": manifest_entries}
    s3.put_object(
        Bucket=BUCKET,
        Key=manifest_key,
        Body=json.dumps(payload, indent=2).encode(),
        ContentType="application/json",
        ServerSideEncryption="AES256",
    )
    summary["manifest_uri"] = f"s3://{BUCKET}/{manifest_key}"
    summary["entries_count"] = len(manifest_entries)
    return summary


def _run_sweep(
    s3: Any, fixture_local_root: Path
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Run a 10-job Sleeve A2 sweep against the fixture cache."""

    # Build a reader rooted at the fixtures prefix.
    class _FixtureReader(data_loader.ThetaCacheReader):
        def __init__(self) -> None:
            super().__init__(
                bucket=BUCKET,
                local_cache_dir=str(fixture_local_root),
                s3_client=s3,
            )

        def _load_manifest(self) -> dict[str, data_loader.CacheManifestEntry]:
            with self._lock:
                if self._manifest is not None:
                    return self._manifest
                obj = s3.get_object(
                    Bucket=BUCKET,
                    Key=f"{FIXTURE_PREFIX}/thetadata-cache/v1/manifest.json",
                )
                payload = json.loads(obj["Body"].read())
                out: dict[str, data_loader.CacheManifestEntry] = {}
                for row in payload.get("entries", []):
                    key = (
                        f"{row['symbol']}|{row['dataset']}|"
                        f"{int(row['year']):04d}|{int(row['month']):02d}"
                    )
                    out[key] = data_loader.CacheManifestEntry(
                        symbol=row["symbol"],
                        dataset=row["dataset"],
                        year=int(row["year"]),
                        month=int(row["month"]),
                        row_count=int(row["row_count"]),
                        sha256=row["sha256"],
                        s3_key=row["s3_key"],
                    )
                self._manifest = out
                return out

    # Patch the kernel's reader factory to use the fixture reader.
    import optionsr_compute.modal_runner as mr

    original = mr._build_reader
    mr._build_reader = lambda: _FixtureReader()
    try:
        # 10-job sweep: 2 symbols x 5 param sets x 1 fold.
        param_grid: list[dict[str, Any]] = [
            {"ema_short": s} for s in (5, 8, 13, 21, 34)
        ]
        wall_start = time.time()
        df = mr.run_local_sweep(
            sleeve="a2",
            universe=["SPY", "QQQ"],
            param_grid=param_grid,
            folds=[("2024-01-02", "2024-03-29")],
            kernel_mode="real",
        )
        wall_seconds = time.time() - wall_start
    finally:
        mr._build_reader = original

    samples = df.head(3).to_dict(orient="records")
    return df, [
        {
            **{k: (v if not isinstance(v, float) else round(v, 6)) for k, v in r.items()}
        }
        for r in samples
    ] + [{"_wall_seconds": round(wall_seconds, 3)}]


def main() -> dict[str, Any]:
    s3 = boto3.Session(profile_name=os.environ.get("AWS_PROFILE", "optionsr")).client(
        "s3"
    )
    summary = _seed_bucket(s3)

    fixture_local_root = Path(
        os.environ.get("OPTIONSR_SMOKE_LOCAL_CACHE", "/tmp/optionsr-smoke-cache")
    )
    fixture_local_root.mkdir(parents=True, exist_ok=True)

    df, samples = _run_sweep(s3, fixture_local_root)
    summary["sweep"] = {
        "rows": len(df),
        "kernel_versions": sorted({str(v) for v in df["kernel_version"]}),
        "samples": samples,
    }
    return summary


if __name__ == "__main__":  # pragma: no cover
    summary = main()
    print(json.dumps(summary, indent=2, default=str))
