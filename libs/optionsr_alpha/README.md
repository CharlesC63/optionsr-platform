# optionsr-alpha

Alpha-mining scaffold for OptionsR research, implementing the core
toolkit from López de Prado's *Advances in Financial Machine Learning*
(AFML):

| Module | AFML chapter | Purpose |
|---|---|---|
| `feature_library` | §3 / §17–§19 | Vectorized indicator + microstructure + options-derived features |
| `triple_barrier` | §3.4 / §4.4 | Triple-barrier labels (`-1, 0, 1`) and sample-uniqueness weighting |
| `meta_labeler` | §3.6 | Secondary classifier that decides "trade or skip" after a primary signal fires |
| `cv_purged` | §7.4 | Purged k-fold CV with embargo to defeat label leakage |

These are research-grade primitives. They feed into:

- The Hypothesis Agent's sleeve research loop (sleeves consume features
  from `feature_library`, label outcomes via `triple_barrier`, train
  `MetaLabeler`s, and validate with `PurgedKFold`).
- The eight-gate validator in `optionsr_compute.eight_gate` (purged-CV
  fold metrics flow back into the existing PSR / DSR gates).

The package is intentionally free of Modal / S3 dependencies so it can
run in unit tests, in-process sleeve research, and inside a Modal sweep
worker without any extra wiring.
