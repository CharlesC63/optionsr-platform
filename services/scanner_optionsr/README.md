# Scanner-OptionsR

Phase 5.5 (Master Plan v2 §5.8) — *catalog* of named, deterministic ranking
scanners over a configurable ticker universe. The cockpit (M14) consumes
`/scanners` to list available scans and `/scanners/{id}` to render the
ranked rows.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Liveness + scanner count. |
| GET | `/version` | Service version. |
| GET | `/scanners` | Catalog: id, title, thesis, data dependencies, params. |
| GET | `/scans` | Alias for `/scanners` (legacy cockpit poll path). |
| GET | `/scanners/{id}?limit=N&...` | Run one scanner; ≤50 rows. |

Each scanner result row is `{rank, ticker, score, score_breakdown, as_of_ts, links}`.

## Scanner catalog

| id | thesis | data dependency |
| --- | --- | --- |
| `gex_compression` | Tickers near zero-gamma flip — sign-flip candidates where dealer hedging switches from damping to amplifying. | UW spot-exposures/strike |
| `unusual_flow` | Aggregate unusual options premium per ticker, side-imbalance reward — the strongest short-horizon signal in §5.8. | UW flow-alerts |
| `iv_rank_high` | Elevated IV rank with rich put skew — premium-selling regime. | UW interpolated-iv |
| `iv_rank_low` | Depressed IV rank — long-vol sleeve candidates. | UW interpolated-iv |
| `dark_pool_concentration` | Largest, concentrated off-exchange prints — institutional accumulation / distribution. | UW darkpool/recent |
| `term_structure_inversion` | Front-month IV > back-month IV — event premium / catalyst flag for calendar sleeves. | UW interpolated-iv |
| `regime_aligned` | Tickers whose net premium sign matches the market-tide regime pill. | UW market-tide + net-prem-ticks |
| `earnings_drift` | Pre-earnings proximity (straddle setups) and post-earnings PEAD candidates from the Benzinga calendar. | Massive Benzinga earnings |

## Local boot

```bash
uv sync --all-extras --all-packages
uvicorn optionsr_service_scanner_optionsr.main:app --port 8003
curl localhost:8003/scanners | jq
```

## Tests

```bash
uv run pytest services/scanner_optionsr/tests \
    --cov=optionsr_service_scanner_optionsr -q
```

The HTTP layer for both UW and Massive/Benzinga is fully mocked through
`httpx.MockTransport`; no test ever touches the real network.

## Determinism contract

* Given identical upstream payloads, a scanner must return identical
  rows in identical order.
* Tie-break: alphabetical by ticker (see `_helpers.rank_rows`).
* No `time.time()` inside scanners; `as_of_ts` is sourced from
  `now_utc()` once per response.
