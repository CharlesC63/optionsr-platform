# Hypotheses

One file per signal version: `{signal_id}_v{N}.md` (matching the YAML in signal_library/).

Use `_template.md` as the starting point.

Required sections (CI-enforced via signal-yaml-gate):
- Sweep Results
- Ablation Results
- Walk-Forward Results

The hypothesis doc is the canonical record. The experiments ledger (Postgres `experiments` table) holds the run-time data.
