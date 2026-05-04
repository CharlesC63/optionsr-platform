# Signal Library

Production signal YAML definitions, one file per signal version.

Filename convention: `{sleeve_id}_{signal_name}_v{N}.yaml`
Example: `b3_capitulation_long_v1.yaml`

CI enforcement (signal-yaml-gate, Job 7):
- Any change here requires a matching `hypotheses/{signal_id}_v{N}.md` doc
- The hypothesis doc must contain Sweep / Ablation / Walk-Forward sections
- See `hypotheses/_template.md`

CODEOWNERS: @CharlesC63 must approve all changes.
