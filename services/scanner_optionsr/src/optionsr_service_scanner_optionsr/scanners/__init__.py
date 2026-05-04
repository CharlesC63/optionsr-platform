"""Scanner catalog.

Importing this module registers every concrete scanner with
:data:`REGISTRY`. The FastAPI app uses ``REGISTRY`` to mount the catalog
endpoint and dispatch ``/scanners/{scanner_id}`` to the right runner.
"""

# Concrete scanners — importing them runs the @register decorator.
from optionsr_service_scanner_optionsr.scanners import (  # noqa: F401  (side effect)
    dark_pool_concentration,
    earnings_drift,
    gex_compression,
    iv_rank_high,
    iv_rank_low,
    regime_aligned,
    term_structure_inversion,
    unusual_flow,
)
from optionsr_service_scanner_optionsr.scanners.base import (
    REGISTRY,
    ScanContext,
    Scanner,
    register,
)

__all__ = ["REGISTRY", "ScanContext", "Scanner", "register"]
