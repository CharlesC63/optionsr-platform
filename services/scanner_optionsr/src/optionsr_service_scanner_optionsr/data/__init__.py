"""Data clients used by the scanners.

* :class:`UnusualWhalesClient` — reused from ``optionsr_data.adapters``.
* :class:`MassiveBenzingaClient` — local thin wrapper for the Benzinga
  earnings calendar partner endpoint (Massive does not yet expose this
  surface in :mod:`optionsr_data.adapters`).
"""

from optionsr_service_scanner_optionsr.data.massive_benzinga import (
    MassiveBenzingaClient,
    MassiveBenzingaError,
)

__all__ = ["MassiveBenzingaClient", "MassiveBenzingaError"]
