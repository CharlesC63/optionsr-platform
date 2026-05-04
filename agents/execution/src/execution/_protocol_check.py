"""Compile-time mypy check that :class:`IBKRBroker` satisfies BrokerProtocol.

This module exists only to surface protocol-conformance errors during the
static-typing pass. It is never imported at runtime (the conditional below
keeps construction out of the import path so the lazy ``ib_async`` import is
not triggered just by loading the package).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from execution.broker import BrokerProtocol
    from execution.ibkr_broker import IBKRBroker

    _broker_proto_check: BrokerProtocol = IBKRBroker(
        host="127.0.0.1",
        port=7497,
        client_id=7,
    )
