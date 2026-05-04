"""IBKR Gateway / TWS setup helper.

Quick reference for getting a paper-trading adapter session running. The full
walkthrough lives in ``docs/ibkr_setup.md``; this module exposes the same
checklist programmatically so a runbook agent can verify pre-flight conditions.
"""

from __future__ import annotations

import os
from typing import Any

from optionsr_data.adapters.ibkr_adapter import (
    _LIVE_PORTS,
    _PAPER_PORTS,
    IBKRConnectionConfig,
)

DOC_PATH = "docs/ibkr_setup.md"

REQUIRED_ENV_VARS: tuple[str, ...] = (
    "IBKR_HOST",
    "IBKR_PORT",
    "IBKR_CLIENT_ID",
)
OPTIONAL_ENV_VARS: tuple[str, ...] = (
    "IBKR_ACCOUNT",
    "IBKR_PAPER",
)

PORT_REFERENCE: dict[int, str] = {
    4002: "IB Gateway, paper account",
    7497: "Trader Workstation, paper account",
    4001: "IB Gateway, live account",
    7496: "Trader Workstation, live account",
}


def env_status(env: dict[str, str] | None = None) -> dict[str, str | None]:
    e = os.environ if env is None else env
    keys = REQUIRED_ENV_VARS + OPTIONAL_ENV_VARS
    return {k: e.get(k) for k in keys}


def preflight_summary(env: dict[str, str] | None = None) -> dict[str, Any]:
    config = IBKRConnectionConfig.from_env(env=env)
    status = env_status(env=env)
    missing_required = [k for k in REQUIRED_ENV_VARS if not status.get(k)]
    return {
        "config": config.describe(),
        "env": status,
        "missing_required_env": missing_required,
        "port_reference": PORT_REFERENCE,
        "paper_ports": sorted(_PAPER_PORTS),
        "live_ports": sorted(_LIVE_PORTS),
        "docs": DOC_PATH,
    }


def quickstart_text() -> str:
    return (
        "1. Install IB Gateway (paper account) from interactivebrokers.com.\n"
        "2. Log in with paper credentials; enable API access in Configuration ->\n"
        "   API -> Settings (Read-Only API off, Allow connections from 127.0.0.1).\n"
        "3. Confirm the listening port is 4002 (Gateway) or 7497 (TWS).\n"
        "4. Set IBKR_HOST / IBKR_PORT / IBKR_CLIENT_ID / IBKR_PAPER in your env.\n"
        "5. From Python: `adapter = IBKRAdapter(IBKRConnectionConfig.from_env())`\n"
        "   then `await adapter.connect()`.\n"
        f"See {DOC_PATH} for the full runbook."
    )
