"""Thin async data adapters for the Regime Agent.

The agent's ``run_forever`` loop calls a single :meth:`DataAdapter.snapshot`
to assemble a :class:`~regime.classifiers.RegimeFeatures` instance for the
current bar. Each individual fetch method returns ``float | None`` so that a
partial outage degrades gracefully — the classifiers handle ``None`` by
returning safe defaults.

This module is intentionally minimal:

- No network logic of its own. Each public method is a *protocol-style*
  pass-through that the Wave-4 swarm (or a future plumbing pass) will fill
  in with real Massive / Unusual Whales calls.
- Every method is async + idempotent so the agent can call them concurrently
  with ``asyncio.gather`` without sequencing concerns.
- A bundled :class:`StaticFeatureProvider` lets unit tests inject fixed
  values without touching ``unittest.mock``. End-to-end tests still mock the
  whole adapter via :class:`AsyncMock` for full I/O isolation.

Real implementations should:

1. Use ``httpx.AsyncClient`` with shared connection pool.
2. Wrap each call in ``optionsr_safety.tenacity_retry`` (or equivalent).
3. Surface latency / failure metrics via the OTEL meter on the agent.

For now the agent treats this module as a black box and the test suite
mocks it wholesale.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from regime.classifiers import RegimeFeatures


class FeatureProvider(Protocol):
    """Async protocol implemented by every data adapter.

    Implementors must return a fully populated :class:`RegimeFeatures`
    instance (any field can be ``None`` if the upstream feed is down).
    """

    async def snapshot(self) -> RegimeFeatures:
        """Return the current feature snapshot."""
        ...


@dataclass
class StaticFeatureProvider:
    """A trivial deterministic provider used by unit tests and demos.

    Holds a single :class:`RegimeFeatures` instance and returns it on every
    ``snapshot()`` call. Useful when a test wants to feed the agent a
    specific scenario without writing an AsyncMock.

    Attributes:
        features: The feature vector returned on every call.
    """

    features: RegimeFeatures

    async def snapshot(self) -> RegimeFeatures:
        """Return the configured features."""
        return self.features


class MassiveUnusualWhalesAdapter:
    """Hybrid adapter that fetches each input from its canonical source.

    Designed to be the production default. Currently every public method is
    a no-op stub that returns ``None``; production wiring is a follow-up
    deliverable owned by the data plumbing track. The agent unit tests do
    not exercise the live network paths — they mock this class wholesale.

    The layout below is deliberate: each fetch is split into its own method
    so that real implementations can swap a single feed (e.g. switch the
    breadth source from UW to NYSE direct) without touching the others.

    Attributes:
        timeout_s: Per-call HTTP timeout in seconds. Defaults to 5.0.
    """

    def __init__(self, timeout_s: float = 5.0) -> None:
        """Initialise with optional HTTP timeout override.

        Args:
            timeout_s: Per-call timeout in seconds.
        """
        self.timeout_s = timeout_s

    # ------------------------------------------------------------------
    # Per-feature fetchers (each returns ``float | None``).
    # ------------------------------------------------------------------

    async def fetch_vix_spot(self) -> float | None:
        """Fetch the latest VIX spot price.

        Returns:
            VIX spot in index points, or ``None`` if the feed is down.
        """
        return None

    async def fetch_vvix_spot(self) -> float | None:
        """Fetch the latest VVIX spot price.

        Returns:
            VVIX spot, or ``None`` if unavailable.
        """
        return None

    async def fetch_es_level(self) -> float | None:
        """Fetch the latest ES (S&P 500 e-mini) front-month level.

        Returns:
            ES level, or ``None`` if unavailable.
        """
        return None

    async def fetch_vix_term_slope(self) -> float | None:
        """Fetch the front-back VIX futures slope (front - back).

        Returns:
            Slope; positive = contango, negative = backwardation.
        """
        return None

    async def fetch_breadth_ratio(self) -> float | None:
        """Fetch NYSE advance / decline ratio for the current session.

        Returns:
            ``advances / max(declines, 1)`` ratio, or ``None``.
        """
        return None

    async def fetch_realized_vol(self, lookback_days: int) -> float | None:
        """Fetch annualised realized volatility for the given lookback.

        Args:
            lookback_days: Lookback window in trading days (20 or 60).

        Returns:
            Annualised RV in decimal form (0.18 = 18%), or ``None``.
        """
        del lookback_days
        return None

    async def fetch_spx_1min_return(self) -> float | None:
        """Fetch the most recent SPX 1-minute log return.

        Returns:
            1-minute log return, or ``None``.
        """
        return None

    async def fetch_news_sentiment(self) -> float | None:
        """Fetch a news sentiment z-score for the current session.

        Returns:
            Sentiment z-score, or ``None``.
        """
        return None

    # ------------------------------------------------------------------
    # Composed snapshot
    # ------------------------------------------------------------------

    async def snapshot(self) -> RegimeFeatures:
        """Assemble a :class:`RegimeFeatures` snapshot.

        Calls each fetcher serially (the per-call cost is dwarfed by the
        60-second tick cadence; concurrent fetching can be added later
        without changing the public contract).

        Returns:
            Populated :class:`RegimeFeatures`.
        """
        return RegimeFeatures(
            vix_spot=await self.fetch_vix_spot(),
            vvix_spot=await self.fetch_vvix_spot(),
            es_level=await self.fetch_es_level(),
            vix_term_slope=await self.fetch_vix_term_slope(),
            breadth_ratio=await self.fetch_breadth_ratio(),
            rv_20d=await self.fetch_realized_vol(20),
            rv_60d=await self.fetch_realized_vol(60),
            spx_1min_return=await self.fetch_spx_1min_return(),
            news_sentiment=await self.fetch_news_sentiment(),
        )


__all__ = [
    "FeatureProvider",
    "MassiveUnusualWhalesAdapter",
    "StaticFeatureProvider",
]
