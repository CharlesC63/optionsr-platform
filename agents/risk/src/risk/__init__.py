"""OptionsR Risk Agent — the Risk Desk.

Risk is the unilateral gatekeeper between Signal Research (candidates) and
Execution (orders). Master Plan §2.5 grants Risk full authority to refuse
any trade. Every refusal is durably recorded in the no-trade ledger.

Public submodules:
- :mod:`risk.policies` — pydantic-settings policy bag + enums.
- :mod:`risk.kelly_sizing` — Quarter-Kelly tier sizing (Lock 12).
- :mod:`risk.pre_trade_checks` — six EV gates + book-level caps + correlation.
- :mod:`risk.portfolio_state` — open positions and Greeks aggregation.
- :mod:`risk.no_trade_ledger` — durable rejection emitter + persister.
- :mod:`risk.agent` — :class:`risk.agent.RiskAgent`.
"""

from __future__ import annotations

__version__ = "0.1.0"
