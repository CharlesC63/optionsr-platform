"""Cemetery — writes cemetery_entry on signal retirement.

Maintains the signal cemetery: structured death certificates to
``s3://optionsr-cemetery/{signal_id}/`` (mocked as a local in-memory
store for dev/test) with a 252-trading-day re-deployment moratorium.

Every retirement triggers:
1. A cemetery_entry message published to the outbox.
2. A ``signal_cemetery`` Postgres row (persisted by the agent).
3. Redis key ``monitor:cemetery:{signal_id}`` with moratorium expiry (TTL).

§2.7: 252-trading-day moratorium on re-deployment after retirement.
§4.5: Structured death certificates to S3 with cause_of_death enum.
"""

from __future__ import annotations

import datetime
import json
import logging
from typing import Any

from optionsr_agent.exceptions import MoratoriumViolation
from optionsr_agent.redis_client import RedisClient

logger = logging.getLogger(__name__)

# Approximate calendar days in 252 trading days (roughly 1 year)
_TRADING_DAYS_MORATORIUM = 252
_CALENDAR_DAYS_MORATORIUM = 365  # conservative approximation


class CemeteryEntry:
    """Represents a single cemetery entry (signal retirement record).

    Attributes:
        signal_id: The signal being retired.
        sleeve_id: Sleeve the signal belonged to.
        retirement_date: Trading date of retirement.
        retirement_reason: Human-readable reason.
        moratorium_until_date: Date before which re-deployment is banned.
        triggering_detector: Which detector triggered retirement.
        s3_certificate_path: S3 URI of the death certificate.
        final_sharpe_252d: Final 252-day rolling Sharpe at retirement.
        total_live_trades: Total live trades executed.
        total_pnl: Total realized P&L string.
        final_kelly_tier: Final Kelly tier at retirement.
    """

    def __init__(
        self,
        signal_id: str,
        sleeve_id: str,
        retirement_date: datetime.date,
        retirement_reason: str,
        triggering_detector: str,
        final_sharpe_252d: str | None = None,
        total_live_trades: int | None = None,
        total_pnl: str | None = None,
        final_kelly_tier: str | None = None,
    ) -> None:
        self.signal_id = signal_id
        self.sleeve_id = sleeve_id
        self.retirement_date = retirement_date
        self.retirement_reason = retirement_reason
        self.triggering_detector = triggering_detector
        self.final_sharpe_252d = final_sharpe_252d
        self.total_live_trades = total_live_trades
        self.total_pnl = total_pnl
        self.final_kelly_tier = final_kelly_tier
        self.moratorium_until_date = _compute_moratorium_date(retirement_date)
        self.s3_certificate_path = f"s3://optionsr-cemetery/{signal_id}/death_certificate.json"

    def to_schema_payload(self, trace_id: str) -> dict[str, Any]:
        """Build a cemetery_entry.v1 payload dict.

        Args:
            trace_id: UUID4 trace identifier string.

        Returns:
            Dict conforming to cemetery_entry.v1.json schema.
        """
        return {
            "trace_id": trace_id,
            "schema_version": 1,
            "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
            "signal_id": self.signal_id,
            "sleeve_id": self.sleeve_id,
            "retirement_date": self.retirement_date.isoformat(),
            "retirement_reason": self.retirement_reason,
            "moratorium_until_date": self.moratorium_until_date.isoformat(),
            "triggering_detector": self.triggering_detector,
            "s3_certificate_path": self.s3_certificate_path,
            "final_sharpe_252d": self.final_sharpe_252d,
            "total_live_trades": self.total_live_trades,
            "total_pnl": self.total_pnl,
            "final_kelly_tier": self.final_kelly_tier,
        }

    def to_death_certificate(self) -> dict[str, Any]:
        """Build the full death certificate dict for S3 storage.

        Returns:
            Dict with complete retirement metadata.
        """
        return {
            "signal_id": self.signal_id,
            "sleeve_id": self.sleeve_id,
            "retirement_date": self.retirement_date.isoformat(),
            "moratorium_until_date": self.moratorium_until_date.isoformat(),
            "retirement_reason": self.retirement_reason,
            "triggering_detector": self.triggering_detector,
            "cause_of_death": self.triggering_detector,
            "final_sharpe_252d": self.final_sharpe_252d,
            "total_live_trades": self.total_live_trades,
            "total_pnl": self.total_pnl,
            "final_kelly_tier": self.final_kelly_tier,
            "s3_certificate_path": self.s3_certificate_path,
            "issued_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        }


class CemeteryWriter:
    """Manages signal cemetery operations.

    In dev/test mode, acts as an in-memory registry with Redis TTL for
    moratorium tracking.  In production, additionally writes to S3.

    Args:
        redis_client: The shared RedisClient for moratorium key storage.
        s3_bucket: S3 bucket name for death certificates (default
            'optionsr-cemetery').  S3 writes are no-ops when boto3 is
            unavailable.
    """

    def __init__(
        self,
        redis_client: RedisClient,
        s3_bucket: str = "optionsr-cemetery",
    ) -> None:
        self._redis = redis_client
        self._s3_bucket = s3_bucket
        # In-memory registry for dev/test (also used as write-through cache)
        self._entries: dict[str, CemeteryEntry] = {}

    async def retire_signal(
        self,
        signal_id: str,
        sleeve_id: str,
        retirement_reason: str,
        triggering_detector: str,
        retirement_date: datetime.date | None = None,
        final_sharpe_252d: str | None = None,
        total_live_trades: int | None = None,
        total_pnl: str | None = None,
        final_kelly_tier: str | None = None,
    ) -> CemeteryEntry:
        """Retire a signal to the cemetery.

        Creates a CemeteryEntry, writes it to Redis for moratorium tracking,
        attempts an S3 write (no-op in dev), and stores in the local registry.

        Args:
            signal_id: Signal being retired.
            sleeve_id: Sleeve of the signal.
            retirement_reason: Human-readable reason.
            triggering_detector: Detector or manual trigger that caused retirement.
            retirement_date: Trading date of retirement (defaults to today).
            final_sharpe_252d: Final 252-day rolling Sharpe.
            total_live_trades: Total live trades.
            total_pnl: Total realized P&L.
            final_kelly_tier: Final Kelly tier.

        Returns:
            The created CemeteryEntry.
        """
        if retirement_date is None:
            retirement_date = datetime.date.today()

        # F-02: Guard against moratorium violation before creating a new entry
        if await self.is_under_moratorium(signal_id):
            existing = self._entries.get(signal_id)
            existing_date = existing.retirement_date.isoformat() if existing else "unknown"
            logger.warning(
                "cemetery_moratorium_violation_blocked",
                extra={
                    "signal_id": signal_id,
                    "existing_retirement_date": existing_date,
                    "rejected_retirement_date": retirement_date.isoformat(),
                },
            )
            raise MoratoriumViolation(
                signal_id=signal_id,
                existing_entry_date=existing_date,
                rejected_retirement_date=retirement_date.isoformat(),
            )

        entry = CemeteryEntry(
            signal_id=signal_id,
            sleeve_id=sleeve_id,
            retirement_date=retirement_date,
            retirement_reason=retirement_reason,
            triggering_detector=triggering_detector,
            final_sharpe_252d=final_sharpe_252d,
            total_live_trades=total_live_trades,
            total_pnl=total_pnl,
            final_kelly_tier=final_kelly_tier,
        )

        self._entries[signal_id] = entry

        # Write moratorium key to Redis (TTL slightly > moratorium period)
        moratorium_ttl_s = _CALENDAR_DAYS_MORATORIUM * 24 * 3600 + 86400
        moratorium_key = f"monitor:cemetery:{signal_id}"
        try:
            await self._redis.set_with_ttl(
                moratorium_key,
                json.dumps(entry.to_death_certificate()),
                ttl_s=moratorium_ttl_s,
            )
        except Exception as exc:
            logger.warning(
                "cemetery_redis_write_failed",
                extra={"signal_id": signal_id, "error": str(exc)},
            )

        # Attempt S3 write (no-op when boto3 is unavailable)
        await self._try_write_s3(signal_id, entry.to_death_certificate())

        logger.info(
            "signal_retired_to_cemetery",
            extra={
                "signal_id": signal_id,
                "sleeve_id": sleeve_id,
                "triggering_detector": triggering_detector,
                "moratorium_until": entry.moratorium_until_date.isoformat(),
            },
        )

        return entry

    async def is_under_moratorium(self, signal_id: str) -> bool:
        """Check if a signal is under the 252-trading-day moratorium.

        First checks the in-memory registry, then falls back to Redis.

        Args:
            signal_id: Signal to check.

        Returns:
            True if the signal is under moratorium, False otherwise.
        """
        if signal_id in self._entries:
            entry = self._entries[signal_id]
            return datetime.date.today() < entry.moratorium_until_date

        # Check Redis
        raw = await self._redis.get(f"monitor:cemetery:{signal_id}")
        if raw is None:
            return False

        try:
            cert = json.loads(raw)
            moratorium_until = datetime.date.fromisoformat(cert["moratorium_until_date"])
            return datetime.date.today() < moratorium_until
        except (json.JSONDecodeError, KeyError, ValueError):
            return False

    def get_entry(self, signal_id: str) -> CemeteryEntry | None:
        """Return the cemetery entry for *signal_id* if present."""
        return self._entries.get(signal_id)

    def list_entries(self) -> list[CemeteryEntry]:
        """Return all cemetery entries."""
        return list(self._entries.values())

    async def _try_write_s3(self, signal_id: str, certificate: dict[str, Any]) -> None:
        """Attempt to write a death certificate to S3.  No-op if unavailable."""
        try:
            import boto3

            s3 = boto3.client("s3")
            key = f"{signal_id}/death_certificate.json"
            s3.put_object(
                Bucket=self._s3_bucket,
                Key=key,
                Body=json.dumps(certificate, indent=2),
                ContentType="application/json",
            )
            logger.info(
                "cemetery_s3_write_ok",
                extra={"signal_id": signal_id, "s3_key": key},
            )
        except ImportError:
            pass  # boto3 not available in dev/test
        except Exception as exc:
            logger.warning(
                "cemetery_s3_write_failed",
                extra={"signal_id": signal_id, "error": str(exc)},
            )


def _compute_moratorium_date(retirement_date: datetime.date) -> datetime.date:
    """Compute the moratorium end date.

    Adds exactly _CALENDAR_DAYS_MORATORIUM calendar days as a conservative
    approximation of 252 trading days.  In production this would step forward
    through a trading calendar, but calendar days are safe (too conservative).

    Args:
        retirement_date: Date of retirement.

    Returns:
        Moratorium end date.
    """
    return retirement_date + datetime.timedelta(days=_CALENDAR_DAYS_MORATORIUM)
