# optionsr-backtest

Phase 1 Sleeve A backtest engine. Implements the design described in
`experiments/sleeve_a/001_hypothesis.md` … `010_first_week_throttle.md`.

Per-bar pipeline:

```
data_loader → signal_engine → decision_engine → ev_gate → position_sizer → fill sim → P&L
                                              ↓
                                     kill_switch (daily halt + sleeve-level pauses)
                                              ↓
                                     replay_writer (parquet matching cockpit ReplayBar)
```

This is the **chart-side** half of the charts-first rule
(`MASTER_LOG.md`). Charts generate trades; UW filters them. UW filtering
is hooked but defaults to passthrough until Phase 2 wires real UW
historical flow (`apply_uw_filter` in `decision_engine.py`).

The seven TOS indicators are imported directly from `optionsr_core.indicators`.

CLI:

```
python -m optionsr_backtest run --symbol NVDA --start 2024-01-01 --end 2024-12-31 \
    --output /tmp/replay_nvda_5m.parquet
```

When `--source synthetic` (default), the engine uses
`optionsr_backtest.fixtures` to generate a deterministic OHLCV panel.
This is also how the cockpit `/replay` demo data is built.
