# ThetaData → S3 Cache Schema (v1)

**Status:** v1 locked. Schema changes require a v2 namespace and a dual-write window.

This document is the source of truth for the on-disk and S3 layout of the
ThetaData cache. Producers (`ThetaDataS3Bulk` on Charles's Mac) and consumers
(`ThetaCacheReader` inside Modal) must conform.

## Bucket layout

All keys live under a single research bucket:

```
s3://optionsr-research-artifacts/thetadata-cache/
└── v1/
    ├── manifest.json
    ├── bars/
    │   └── symbol={SYMBOL}/year={Y}/month={M}/data.parquet
    ├── options_chains/
    │   └── symbol={SYMBOL}/year={Y}/month={M}/data.parquet
    └── eod_greeks/
        └── symbol={SYMBOL}/year={Y}/month={M}/data.parquet
```

Hive-style partitioning: `symbol={SYMBOL}/year={Y}/month={M}`. `Y` is four-digit
zero-padded; `M` is two-digit zero-padded. `SYMBOL` is the upper-case OCC root
(`SPY`, `QQQ`, …). One Parquet file per symbol-month; rewrite-in-place on
re-pull.

The `v1/` prefix is permanent. A future schema change creates `v2/` alongside
`v1/`. Producers dual-write during the migration window; consumers explicitly
opt-in to `v2`.

## Datasets

### `bars` — daily underlying OHLCV

Source: `/v3/stock/history/eod`.

| column | dtype | notes |
| --- | --- | --- |
| `symbol` | `string` | OCC root, upper-case |
| `date` | `date32[day]` | UTC trading date |
| `open` | `float64` | session open |
| `high` | `float64` | session high |
| `low` | `float64` | session low |
| `close` | `float64` | session close |
| `volume` | `int64` | session share volume |
| `adj_close` | `float64` | dividend- and split-adjusted close (mirrors close when no adjustments) |
| `bid` | `float64` | end-of-day NBBO bid (from EOD report) |
| `ask` | `float64` | end-of-day NBBO ask |
| `count` | `int64` | trade count |
| `source` | `string` | `"thetadata.v3.stock.history.eod"` |
| `pulled_at` | `timestamp[us, UTC]` | when this row was written |

### `options_chains` — daily chain snapshots

Source: `/v3/option/history/eod` with `expiration=*` (full-chain bulk pull).
One row per `(symbol, expiration, strike, right, asof_date)`.

| column | dtype | notes |
| --- | --- | --- |
| `symbol` | `string` | OCC root |
| `asof_date` | `date32[day]` | snapshot date (UTC) |
| `expiration` | `date32[day]` | option expiration |
| `strike` | `float64` | strike price in dollars |
| `right` | `string` | `"C"` or `"P"` |
| `bid` | `float64` | EOD NBBO bid |
| `ask` | `float64` | EOD NBBO ask |
| `last` | `float64` | EOD last trade price |
| `volume` | `int64` | session volume |
| `open_interest` | `int64` | EOD open interest |
| `iv` | `float64` | implied volatility (server-computed) |
| `delta` | `float64` | first-order Greek (server-computed) |
| `gamma` | `float64` | |
| `theta` | `float64` | |
| `vega` | `float64` | |
| `underlying_price` | `float64` | underlying anchor used in greek calc |
| `source` | `string` | `"thetadata.v3.option.history.eod"` |
| `pulled_at` | `timestamp[us, UTC]` | |

Greeks are best-effort — `null` when ThetaData declines to compute (e.g.
zero-bid contracts). Consumers must handle `null` defensively.

### `eod_greeks` — end-of-day full Greek surface

Source: `/v3/option/history/greeks/eod` (PRO-tier endpoint, 44-column response).
One row per `(symbol, expiration, strike, right, asof_date)`. Superset of the
`options_chains` Greeks, plus 2nd- and 3rd-order Greeks.

| column | dtype | notes |
| --- | --- | --- |
| `symbol` | `string` | OCC root |
| `asof_date` | `date32[day]` | |
| `expiration` | `date32[day]` | |
| `strike` | `float64` | |
| `right` | `string` | `"C"` / `"P"` |
| `delta` | `float64` | 1st order |
| `theta` | `float64` | |
| `vega` | `float64` | |
| `rho` | `float64` | |
| `epsilon` | `float64` | |
| `lambda_` | `float64` | renamed from reserved Python keyword |
| `gamma` | `float64` | 2nd order |
| `vanna` | `float64` | |
| `charm` | `float64` | |
| `vomma` | `float64` | |
| `veta` | `float64` | |
| `vera` | `float64` | |
| `speed` | `float64` | 3rd order |
| `zomma` | `float64` | |
| `color` | `float64` | |
| `ultima` | `float64` | |
| `dual_delta` | `float64` | |
| `dual_gamma` | `float64` | |
| `d1` | `float64` | Black-Scholes d1 |
| `d2` | `float64` | Black-Scholes d2 |
| `iv` | `float64` | implied vol |
| `iv_error` | `float64` | computed IV error band |
| `underlying_price` | `float64` | anchor used in calc |
| `source` | `string` | `"thetadata.v3.option.history.greeks.eod"` |
| `pulled_at` | `timestamp[us, UTC]` | |

## Manifest

A single JSON object at `s3://optionsr-research-artifacts/thetadata-cache/v1/manifest.json`.
The producer writes it atomically: write to `manifest.json.staging`, then
`CopyObject` over the canonical key, then delete the staging key. Concurrent
writers on a single Mac are not supported (the bulk driver enforces a local
file lock).

```json
{
  "schema_version": "v1",
  "updated_at": "2026-05-03T12:34:56.789012+00:00",
  "entries": [
    {
      "symbol": "SPY",
      "dataset": "bars",
      "year": 2024,
      "month": 1,
      "row_count": 21,
      "written_at": "2026-05-03T12:30:01.123456+00:00",
      "kernel_version": "1.0.0-real",
      "sha256": "…64-hex…",
      "s3_key": "thetadata-cache/v1/bars/symbol=SPY/year=2024/month=01/data.parquet"
    }
  ]
}
```

`sha256` is the SHA-256 of the Parquet file body; consumers verify before
trusting a local cache. `kernel_version` is the version of the bulk driver
that produced the partition (so we can invalidate ranges if the driver changes
its semantics).

## Atomicity & resume

* The bulk driver writes a `.in-progress` sentinel under each partition prefix
  before fetching, removes it after the Parquet upload succeeds, and re-checks
  the manifest before re-pulling. A crashed run leaves the sentinel; the next
  run treats the partition as missing.
* Manifest updates are append-or-replace per `(symbol, dataset, year, month)`
  tuple. The producer reads the existing manifest, mutates, and re-writes
  through the staging-rename dance.
* Re-pulls are idempotent: same input range → same Parquet bytes (modulo
  `pulled_at`, which is excluded from the SHA-256 by writing the file with
  `pulled_at` as a single-value column).

## Versioning policy

* `v1/` is locked. No column adds, drops, or type changes.
* A v2 design starts a separate prefix (`v2/`). Producer is opt-in
  (`--schema-version v2`); consumers default to `v1` until `v2` is the only
  populated prefix for the requested range.
* The migration window must overlap by at least one full bulk-pull cycle so
  Modal-side consumers can switch atomically.
