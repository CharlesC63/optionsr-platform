"""OptionsR universe builder — spec-target 150-200 liquid optionable equities.

Locked 2026-05-01 per Decision Lock 5
(``optionsr_logs/decisions/2026-05-01_universe_lock.md``).

Public API:

* :class:`UniverseConfig`       — typed config loader for spec_target.yaml
* :class:`UniverseBuilder`      — apply inclusion/exclusion criteria
* :class:`UniverseSnapshot`     — frozen membership + diff metadata
* :func:`load_config`           — convenience config loader
"""

from optionsr_universe.builder import (
    UniverseBuilder,
    UniverseCandidate,
    UniverseSnapshot,
)
from optionsr_universe.config import UniverseConfig, load_config

__all__ = [
    "UniverseBuilder",
    "UniverseCandidate",
    "UniverseConfig",
    "UniverseSnapshot",
    "load_config",
]
