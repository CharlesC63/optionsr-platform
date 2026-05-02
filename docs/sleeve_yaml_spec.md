# Sleeve YAML Specification

A "sleeve" in OptionsR is a self-contained trading strategy with its own
universe, indicators, ensemble, sizing, structure, and exits. Each sleeve
is described by a single YAML file under `configs/sleeves/`. The
authoritative schema lives at `configs/sleeves/schema.py` as the Pydantic
`SleeveConfig` model. Any change to the spec starts there.

This document is the human-readable companion to that schema.

## File location and naming

```
configs/sleeves/sleeve_<id>.yaml
```

Common ids:

| ID    | Long name                                |
| ----- | ---------------------------------------- |
| A     | Trend Long                               |
| A2    | Trend Long, hedged                       |
| B3    | Capitulation reversal                    |
| MR    | Mean reversion                           |
| 0DTE  | Zero-days-to-expiry intraday             |

## Top-level keys

| Key            | Type                | Required | Notes                                                   |
| -------------- | ------------------- | -------- | ------------------------------------------------------- |
| `sleeve_id`    | string              | yes      | Short id, used as a primary key                         |
| `sleeve_name`  | string              | yes      | Human-readable name                                     |
| `description`  | string              | yes      | One-paragraph description                               |
| `enabled`      | bool                | no       | Defaults to `false`. Live trading requires `true`       |
| `universe`     | list of tickers     | no       | Defaults to empty                                       |
| `indicators`   | list of IndicatorRef| no       | Charts that generate the signal                         |
| `uw_filters`   | list of UWFilter    | no       | Unusual Whales filters; never triggers, only filters    |
| `ensemble`     | EnsembleSpec        | yes      | Multi-lookback ensemble; mandatory                      |
| `sizing`       | SizingSpec          | no       | Defaults to eighth-Kelly with hard caps                 |
| `structure`    | StructureSpec       | yes      | Option structure                                        |
| `exit`         | ExitSpec            | no       | Defaults to 50% profit target / 50% stop / 7 DTE time   |

## IndicatorRef

```yaml
indicators:
  - name: ten_x_bars
    params:
      adx_period: 14
      di_period: 14
```

Allowed `name` values mirror the seven TOS indicators implemented under
`libs/optionsr_core/src/optionsr_core/indicators/`. `params` is free-form
but is validated by the indicator at runtime.

## UWFilter

```yaml
uw_filters:
  - name: net_premium_minimum
    params:
      threshold_usd: 250000
```

Filters are applied after a chart-driven signal triggers. They can veto
a trade but they cannot create one. This is enforced in code by the
`TradeFilterSource` protocol.

## EnsembleSpec

```yaml
ensemble:
  class: trend
  lookbacks: [10, 20, 60, 120, 252]
  agreement_threshold: 0.6
```

Required. The `class` value selects which mandatory lookback set the
backtest engine compares against.

| Class            | Mandatory lookbacks         |
| ---------------- | --------------------------- |
| `trend`          | 10, 20, 60, 120, 252        |
| `b3_capitulation`| 10, 20, 40, 60, 120         |
| `mean_reversion` | 2, 5, 10, 20                |

You may include additional lookbacks beyond the mandatory set. You may
not omit any of the mandatory ones for a sleeve in that class.

`agreement_threshold` is the fraction of lookbacks that must agree for
the ensemble to fire. Default is 0.6.

## SizingSpec

```yaml
sizing:
  kelly_tier: eighth        # only eighth, quarter, half, three_quarter
  haircut: 0.5
  caps:
    per_name_usd: 300.0
    per_sleeve_pct: 0.25
    per_day_pct: 0.02
    per_iv_vega_pct: 0.01
```

The `kelly_tier` enum deliberately omits `full`. Eighth-Kelly is the only
allowed tier for the first 100 closed trades on any new sleeve. The other
three tiers may be unlocked once a sleeve passes its graduation criteria.

The four `caps` values mirror the defaults in
`optionsr_safety.PositionCaps`. They are floors. You can tighten them in
the YAML but you cannot loosen them beyond the safety library defaults.

## StructureSpec

```yaml
structure:
  type: long_call           # see schema for allowed values
  dte_min: 14
  dte_max: 60
  delta_target: 0.4
```

`type` must be one of: `long_call`, `long_put`, `call_debit_spread`,
`put_debit_spread`, `iron_condor`, `calendar`, `diagonal`, `naked_put`.

## ExitSpec

```yaml
exit:
  profit_target_pct: 0.5
  stop_loss_pct: 0.5
  time_stop_dte: 7
```

All exit values are required by the engine; defaults are sensible for
trend sleeves and conservative enough for capitulation sleeves.

## Validation

Run validation locally before committing:

```python
from configs.sleeves.schema import load_sleeve_yaml
sleeve = load_sleeve_yaml("configs/sleeves/sleeve_A.yaml")
```

CI runs the same validation on every YAML in `configs/sleeves/` and fails
the build on any schema error. The build also fails if a sleeve declares
`enabled: true` without an `ensemble` block that satisfies the mandatory
lookback set for its class.

## Full example

See `configs/sleeves/sleeve_A.yaml` for a working example that validates
end to end.
