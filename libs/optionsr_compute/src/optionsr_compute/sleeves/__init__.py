"""Research-side sleeve modules used by the optionsr_compute sweep driver.

Each sleeve module owns its parameter grid, universe, gate carve-outs,
and post-sweep promotion check. Live trading scanners that fire inside
the recommendation engine live separately under
``agents/hypothesis/src/optionsr_hypothesis/sleeves/``.
"""

from __future__ import annotations

__all__: list[str] = []
