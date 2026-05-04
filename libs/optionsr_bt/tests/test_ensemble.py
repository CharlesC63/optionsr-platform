"""Tests for the multi-lookback ensemble guard."""

from __future__ import annotations

import pytest
from optionsr_bt.ensemble import MANDATORY_ENSEMBLES, require_ensemble


def test_full_trend_set_passes() -> None:
    require_ensemble("trend", list(MANDATORY_ENSEMBLES["trend"]))


def test_single_lookback_rejected() -> None:
    with pytest.raises(ValueError, match="Single-lookback"):
        require_ensemble("trend", [60])


def test_unknown_class_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown ensemble class"):
        require_ensemble("not-a-class", [10, 20])


def test_missing_required_lookbacks_rejected() -> None:
    with pytest.raises(ValueError, match="missing mandatory lookbacks"):
        require_ensemble("trend", [10, 20])
