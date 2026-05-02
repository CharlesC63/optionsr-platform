# research

OptionsR sleeve research kernels, macro data loaders, and sleeve-specific
gate filters.

| Module | Purpose |
|---|---|
| `research.data.macro_regime_loader` | VIX/VIX3M term-structure, HYG/LQD credit, SPY realised-vol panel for Sleeve M |
| `research.gates.tail_hedge_effectiveness` | §2.7 carve-out gate replacing the standard EV gate for long-vol overlays |
| `research.sleeves.sleeve_m` | Sleeve M (long-vol tail-hedge overlay) walk-forward research kernel |

The Sleeve M sweep driver lives at
`libs/optionsr_compute/scripts/run_m_research.py`.
