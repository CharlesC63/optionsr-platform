"""M11.4 Sleeve A SPY canary sweep harness.

Use `python -m scripts.m11_sweep.run_canary --smoke|--full`.
"""
__version__ = "0.1.0"
# Intentionally do NOT eagerly import submodules — keeps `python -m` import
# graph minimal and avoids dragging optionsr_* deps unless run_canary is used.
