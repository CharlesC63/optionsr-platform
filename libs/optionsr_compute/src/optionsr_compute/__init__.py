"""OptionsR research compute substrate.

Public surface:

- :mod:`optionsr_compute.modal_app` — Modal :class:`App` and shared image
- :mod:`optionsr_compute.modal_runner` — sweep fan-out + S3 artifact writer
- :mod:`optionsr_compute.eight_gate` — pure-Python validator (Sleeve Plan v1 sec 6.6)
- :mod:`optionsr_compute.cli` — ``python -m optionsr_compute.cli sweep ...``
"""

from __future__ import annotations

__version__ = "0.0.1"

__all__ = ["__version__"]
