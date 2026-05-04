"""Shared fixtures for optionsr_ml tests.

Preloading numpy here avoids a known incompatibility between numpy's
"cannot load module more than once per process" guard and coverage's
sys.monitoring tracer when shap (which pulls in numba) is involved.
"""

from __future__ import annotations

import numpy  # noqa: F401  -- intentional preload, see module docstring
