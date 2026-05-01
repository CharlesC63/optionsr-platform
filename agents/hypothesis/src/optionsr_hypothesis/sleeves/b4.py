"""Sleeve B4 — Reserved Slot (intentionally dormant per Sleeve Plan v1 §2.6).

The OptionsR ``Sleeve_Research_Plan_v1.md`` enumerates 12 sleeves, B4 among
them, but contains *no* §B4 specification. The bearish-fade hypothesis that
the original B4 placeholder reserved was elevated and fully specified as
**Sleeve QB — Quick Bearish Mean Reversion** in §2.6, which states verbatim:

    "Sleeve QB is the underspecified B4 elevated to a fully specified setup."

That is, **the active scanner that owns the bearish-fade alpha is QB, not B4**.
B4 is preserved as a present-but-dormant module so that:

1. The 12-sleeve plugin surface enumerated in Master Plan v2 §2.3 (and
   mirrored in :mod:`optionsr_hypothesis.sleeves.__init__`) stays intact —
   no sleeve id is silently dropped from the registry.
2. Future research that revives a *distinct* B4 (e.g. multi-day fade, a
   true post-bounce short on a different timeframe than QB's 1-5 day hold,
   or any new hypothesis that does not duplicate QB) has a dedicated home
   ready to receive it without touching the registry or dispatcher contract.

This scanner therefore:

- Declares an **empty** ``applicable_regimes`` tuple. The dispatcher
  (:class:`optionsr_hypothesis.dispatcher.Dispatcher`) short-circuits on
  the empty-tuple check at the top of ``applicable()``, so B4 is never
  invoked under any regime — it cannot leak candidates even if ``scan``
  were buggy.
- Returns an empty :class:`SleeveScanResult` from ``scan`` regardless of
  input ``MarketState`` — defence-in-depth so that *if* a caller bypasses
  the dispatcher (e.g. a test, a future "force-scan" diagnostic), B4 still
  produces zero candidates and zero research requests.

Reviving B4 requires:

1. Adding a ``§2.x Sleeve B4`` block to ``Sleeve_Research_Plan_v1.md``
   with thesis, signal stack, and validation plan — distinct from QB
   (otherwise QB is the correct home).
2. Populating ``applicable_regimes`` and replacing the no-op ``scan``
   with real logic.
3. Updating the dormancy tests in
   ``tests/test_sleeve_b4_dormancy.py`` and
   ``tests/test_sleeve_stubs.py::test_b4_*`` to instead assert active
   behaviour, parallel to the live sleeves.
"""

from __future__ import annotations

from dataclasses import dataclass

from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)


@dataclass(frozen=True)
class SleeveB4:
    """B4 reserved slot — always dormant until research revives it.

    Per Sleeve Research Plan v1 §2.6, the bearish-fade logic that this
    slot originally reserved was elevated to Sleeve QB. B4 stays in the
    registry to preserve the 12-sleeve plugin surface (Master Plan v2
    §2.3) and to give a distinct future B4 hypothesis a stable home.
    """

    id: str = "B4"
    applicable_regimes: tuple[RegimeBands, ...] = ()

    def scan(self, _state: MarketState) -> SleeveScanResult:
        """Always return an empty result.

        The dispatcher's ``applicable()`` already excludes B4 because
        ``applicable_regimes`` is empty. This method is a defence-in-depth
        no-op so direct callers (tests, diagnostics) still observe zero
        candidates and zero research requests.
        """
        return SleeveScanResult()


SCANNER: SleeveScanner = SleeveB4()


__all__ = ["SCANNER", "SleeveB4"]
