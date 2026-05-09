# Sleeve A SPY Canary — spy_canary_v1

_Generated 2026-05-06T05:37:08.200784+00:00_


Config hash: `2f36c318778aa5c3`


Fixture: `/Users/charleslyding/Documents/GitHub/optionsr-platform/tests/fixtures/sleeve_a_smoke_v1.json`


## Sleeve Config

| field | value |
| --- | --- |
| `universe` | ['SPY'] |
| `start` | 2024-01-02 |
| `end` | 2024-12-31 |
| `emas` | [8, 13, 21, 34, 55, 89] |
| `min_indicator_confluence` | 4 |
| `lookbacks` | [10, 20, 60, 120, 252] |
| `dte_min` | 30 |
| `dte_max` | 90 |
| `long_call_delta_min` | 0.5500 |
| `long_call_delta_max` | 0.7500 |
| `vert_long_delta` | 0.5000 |
| `vert_short_delta` | 0.3000 |
| `iv_pctile_threshold` | 0.6000 |
| `ev_haircut` | 0.5000 |
| `kelly_fraction` | 0.1250 |
| `per_name_cap_usd` | 300.0000 |
| `daily_risk_cap_usd` | 120.0000 |
| `scale_in` | False |
| `sleeve_id` | A |
| `sleeve_version` | spy_canary_v1 |


## Backtest Summary


### SPY

| field | value |
| --- | --- |
| `n_trades` | 0 |
| `n_bars_in` | 252 |
| `n_bars_result` | 252 |
| `final_equity_usd` | 6000.0000 |
| `final_pnl_usd` | 0.0000e+00 |
| `n_winners` | 0 |
| `n_losers` | 0 |
| `data_sha` | b98050d4b87b4c79 |
| `n_chain_parquets` | 12 |
| `first_chain_parquet` | 01.parquet |
| `last_chain_parquet` | 12.parquet |
| `equity_len` | 0 |
| `rich_unused_params` | ... |
| `raw_result_type` | BacktestResult |


## Walk-Forward (Lock 4 grading)

| field | value |
| --- | --- |


## Eight-Gate Validator

| field | value |
| --- | --- |


## Deflated Sharpe (Bailey-LdP)

| field | value |
| --- | --- |


## PBO (CSCV S=16)

| field | value |
| --- | --- |


## CPCV (López de Prado §12.5)

| field | value |
| --- | --- |
| `n_times_available` | 252 |


---
_M11.4 SPY canary, trigger-only, no scale-in._
