# optionsr-core

Core library: config schemas, EV math, Kelly sizer, indicator implementations.

## Locked rules encoded here

### Charts birth trades. UW filters them. Never reverse.

The 7 ThinkOrSwim indicators (in `src/optionsr_core/indicators/`) are the only signal originators. Every code path that consumes Unusual Whales data treats it as a filter that can KILL a candidate trade, never as a signal that can BIRTH one. Reversing this is the defect that caused the prior NVDA loss.

If you find yourself writing a function that takes UW data and emits a buy signal without an indicator firing first, stop, reread `CLAUDE.md`, and use the indicator stack as the trigger.

### Indicator parity gate

All 7 indicators must reach >99% bar-by-bar parity with their TOS source before the sleeve YAML can reference them. The parity validation indicator is `ten_x_bars` because it has the simplest math (DMI/ADX) and is the easiest to validate first.

## Modules

- `config/` — Pydantic schemas for sleeves, sizing, EV gates
- `ev/` — EV math: theoretical EV per structure, EV haircut test, two-sided self-quote check
- `kelly/` — Kelly sizer, with tier transitions enforced (Eighth -> Quarter -> Half -> Three-quarter, never Full)
- `indicators/` — the 7 TOS indicators
  - `_base.py` — `Indicator` base class, `IndicatorResult` dataclass
  - `ten_x_bars.py` — DMI/ADX trend-state painter (FULLY IMPLEMENTED, parity validation indicator)
  - `quant_pivots.py` — TODO (Phase 2)
  - `momentum_continuation.py` — TODO (Phase 2)
  - `reversal_swing.py` — TODO (Phase 2)
  - `ready_aim_fire.py` — TODO (Phase 2)
  - `hilo_pro.py` — TODO (Phase 2)
  - `squeeze_ultra.py` — TODO (Phase 2)

## Indicator usage

```python
import pandas as pd
from optionsr_core.indicators import TenXBars

df = pd.read_csv("spy_daily.csv", parse_dates=["date"], index_col="date")
result = TenXBars().compute(df)
# result.values: pd.Series of {-1, 0, +1}, indexed by bar
# result.metadata["volume_strength"]: pd.Series[bool]
```

## Tests

```bash
uv run pytest libs/optionsr_core
```

The `test_ten_x_bars.py` parity test loads a TOS CSV export from `test_fixtures/spy_daily_2years.csv` if present and asserts >99% match. The CSV is a manual deliverable from Charles; the test is skipped if the fixture is missing.
