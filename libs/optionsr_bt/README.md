# optionsr-bt

Backtest engine + walk-forward harness + Combinatorial Purged Cross-Validation harness.

## Locked rule encoded here

**Multi-lookback ensembles are mandatory.** No single-lookback signal goes
live. The backtest harness in this lib enforces an ensemble dimension on
every signal it tests.

Mandatory lookback ensembles per signal class:

- Trend: ``[10, 20, 60, 120, 252]``
- B3-Ensemble (capitulation): ``[10, 20, 40, 60, 120]``
- Mean reversion: ``[2, 5, 10, 20]``

Sleeve YAML files declare which ensemble class they belong to; the harness
refuses to run a single-lookback configuration.

## Modules

- ``engine.py`` — event-driven backtest core (TODO Phase 1)
- ``walk_forward.py`` — rolling-origin walk-forward harness (TODO)
- ``cpcv.py`` — Combinatorial Purged Cross-Validation per Lopez de Prado (TODO)
- ``ensemble.py`` — multi-lookback ensemble enforcement (TODO)
- ``metrics.py`` — DSR, PBO, Sharpe-equivalent, drawdown helpers (TODO)
