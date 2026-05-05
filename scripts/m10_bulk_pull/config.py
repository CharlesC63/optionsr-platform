"""Static config for the M10 bulk pull.

All paths and endpoints live here so the orchestrator and worker scripts
agree on a single source of truth. Anything secret is loaded via
:mod:`secrets` rather than imported from this module.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path


def _data_root() -> Path:
    """Root of local parquet output. Overridable for tests via env var."""
    return Path(os.environ.get("OPTIONSR_DATA_ROOT", str(Path.home() / "optionsr-data")))


@dataclass(frozen=True)
class Paths:
    """Filesystem layout for the bulk pull. All subtrees are created on demand."""

    root: Path
    theta_chains_eod: Path
    theta_chains_intraday: Path
    massive_stocks_eod: Path
    massive_stocks_intraday_5min: Path
    massive_corp_actions: Path
    massive_fundamentals: Path
    meta: Path
    state_db: Path
    sync_log: Path
    cron_log: Path
    quality_report: Path

    @classmethod
    def build(cls, root: Path | None = None) -> Paths:
        r = (root or _data_root()).expanduser().resolve()
        meta = r / "_meta"
        return cls(
            root=r,
            theta_chains_eod=r / "theta" / "chains_eod",
            theta_chains_intraday=r / "theta" / "chains_intraday",
            massive_stocks_eod=r / "massive" / "stocks_eod",
            massive_stocks_intraday_5min=r / "massive" / "stocks_intraday_5min",
            massive_corp_actions=r / "massive" / "corp_actions",
            massive_fundamentals=r / "massive" / "fundamentals",
            meta=meta,
            state_db=meta / "pull_state.sqlite",
            sync_log=meta / "sync.log",
            cron_log=meta / "cron.log",
            quality_report=meta / "data_quality_report.html",
        )

    def ensure(self) -> None:
        for p in (
            self.root,
            self.theta_chains_eod,
            self.theta_chains_intraday,
            self.massive_stocks_eod,
            self.massive_stocks_intraday_5min,
            self.massive_corp_actions,
            self.massive_fundamentals,
            self.meta,
        ):
            p.mkdir(parents=True, exist_ok=True)


# AWS / S3
AWS_REGION: str = os.environ.get("AWS_REGION", "us-east-1")
AWS_PROFILE: str = os.environ.get("AWS_PROFILE", "optionsr")
S3_BUCKET: str = "optionsr-thetadata-569016464204-us-east-1"

# AWS Secrets Manager paths
SECRET_THETADATA: str = "optionsr/prod/thetadata/token"
SECRET_IBKR_USER: str = "optionsr/prod/ibkr/username"
SECRET_IBKR_PASS: str = "optionsr/prod/ibkr/password"

# ThetaData Terminal v3 — local REST endpoint that the operator runs on
# their Mac. The Java terminal binds to 25510 by default.
THETADATA_BASE_URL: str = os.environ.get("THETADATA_BASE_URL", "http://127.0.0.1:25510")
THETADATA_TIMEOUT_S: float = 60.0
THETADATA_MAX_RETRIES: int = 5

# Massive (equities + fundamentals)
MASSIVE_BASE_URL: str = os.environ.get("MASSIVE_BASE_URL", "https://api.massive.com")
MASSIVE_API_KEY_ENV: str = "MASSIVE_API_KEY"
MASSIVE_TIMEOUT_S: float = 30.0
MASSIVE_MAX_RETRIES: int = 5

# Date range for the backfill (inclusive).
PULL_START: date = date(2016, 1, 1)
PULL_END: date = date(2026, 5, 4)

# Strike-window heuristics. Pulling all listed strikes is wasteful — every
# chain has hundreds of deep wings that never trade. We bound the universe
# of strikes by a percentage of underlying close.
EOD_STRIKE_WINDOW_PCT: float = 0.30
INTRADAY_STRIKE_WINDOW_PCT: float = 0.15
EOD_MAX_DTE_DAYS: int = 365
INTRADAY_MAX_DTE_DAYS: int = 90

# Heuristic cap on "listed" lookahead. ThetaData's
# ``/v3/option/list/expirations`` returns ALL expirations *currently*
# known on a symbol (~2036 entries for SPY across 2016-2026). Probing a
# 2024-listed expiration against a 2016 start_date always returns HTTP
# 472 ("No data found"). Filter the planner so we only enqueue
# expirations that were plausibly listed by ``start``: weeklies/
# monthlies are typically listed 9-12 months out, and LEAPs are capped
# at ~2.7 years out by industry convention. 3 years is generous enough
# to never miss a real listing.
LISTING_LOOKAHEAD_DAYS: int = 3 * 365

# Concurrency. ThetaData Terminal v3 is a single-process local server; the
# practical bottleneck is its internal queue plus the local disk. 4 workers
# is a sane starting point on a Mac with an NVMe SSD.
DEFAULT_WORKERS: int = 4

# Retry / backoff knobs (consumed by tenacity).
HTTP_BACKOFF_INITIAL_S: float = 0.5
HTTP_BACKOFF_MAX_S: float = 30.0


__all__ = [
    "AWS_PROFILE",
    "AWS_REGION",
    "DEFAULT_WORKERS",
    "EOD_MAX_DTE_DAYS",
    "EOD_STRIKE_WINDOW_PCT",
    "HTTP_BACKOFF_INITIAL_S",
    "HTTP_BACKOFF_MAX_S",
    "INTRADAY_MAX_DTE_DAYS",
    "INTRADAY_STRIKE_WINDOW_PCT",
    "LISTING_LOOKAHEAD_DAYS",
    "MASSIVE_API_KEY_ENV",
    "MASSIVE_BASE_URL",
    "MASSIVE_MAX_RETRIES",
    "MASSIVE_TIMEOUT_S",
    "Paths",
    "PULL_END",
    "PULL_START",
    "S3_BUCKET",
    "SECRET_IBKR_PASS",
    "SECRET_IBKR_USER",
    "SECRET_THETADATA",
    "THETADATA_BASE_URL",
    "THETADATA_MAX_RETRIES",
    "THETADATA_TIMEOUT_S",
]
