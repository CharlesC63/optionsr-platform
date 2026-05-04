"""Compatibility shim — the real client lives in :mod:`.clients.scanner_client`.

The Cockpit's top-level ``scanner_client`` import surface is kept stable
(used by tests and ``main.lifespan``) while the implementation now sits
alongside the other downstream-service clients in :mod:`.clients`.
"""

from __future__ import annotations

from .clients.scanner_client import ScannerClient, ScannerClientError

__all__ = ["ScannerClient", "ScannerClientError"]
