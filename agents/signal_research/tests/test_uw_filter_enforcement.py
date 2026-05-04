"""UW (Unusual Whales) filter enforcement — Phase 4 DoD.

Master Plan v2 §C / §8: "Charts generate trades. UW filters them. Never
reverse."  Unusual Whales is a *post-candidate filter*; declaring it as
the primary signal generator must raise ``pydantic.ValidationError``.

These tests pin down :func:`signal_research.policies.validate_signal_config`
as the single enforcement chokepoint.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from signal_research.policies import (
    SignalConfig,
    validate_signal_config,
)

# ---------------------------------------------------------------------------
# Required Phase 4 DoD test cases
# ---------------------------------------------------------------------------


def test_uw_as_primary_generator_raises_validation_error() -> None:
    """The canonical Phase 4 DoD invariant: UW as primary → ValidationError."""
    cfg = {
        "signal_id": "b3_uw_primary",
        "primary_generator": "unusual_whales",
        "post_candidate_filters": [],
    }
    with pytest.raises(ValidationError) as exc_info:
        validate_signal_config(cfg)
    # Make the failure explicit: it must be the UW-as-primary rule that
    # fires, not (e.g.) a missing-field rule on signal_id.
    assert "Unusual Whales" in str(exc_info.value)
    assert "primary_generator" in str(exc_info.value).lower() or "primary" in str(exc_info.value)


def test_uw_as_post_candidate_filter_passes() -> None:
    """UW is the *expected* placement: post-candidate filter list."""
    cfg = {
        "signal_id": "b3_capitulation_long",
        "primary_generator": "ema_stack",
        "post_candidate_filters": ["unusual_whales", "premium_dominance"],
    }
    result = validate_signal_config(cfg)
    assert isinstance(result, SignalConfig)
    assert result.primary_generator == "ema_stack"
    assert "unusual_whales" in result.post_candidate_filters


def test_no_uw_passes() -> None:
    """A config that doesn't mention UW at all is fine."""
    cfg = {
        "signal_id": "macro_momentum_v1",
        "primary_generator": "regime_breadth",
        "post_candidate_filters": ["term_structure"],
    }
    result = validate_signal_config(cfg)
    assert result.signal_id == "macro_momentum_v1"
    assert result.primary_generator == "regime_breadth"


def test_uw_in_filter_chain_with_primary_set_passes() -> None:
    """Larger filter chain: UW is one of several post filters; primary is non-UW."""
    cfg = {
        "signal_id": "b3_capitulation_long_v2",
        "primary_generator": "capitulation_intraday",
        "post_candidate_filters": [
            "premium_dominance",
            "gex",
            "dark_pool",
            "unusual_whales",
        ],
    }
    result = validate_signal_config(cfg)
    assert result.primary_generator == "capitulation_intraday"
    assert result.post_candidate_filters[-1] == "unusual_whales"


# ---------------------------------------------------------------------------
# Alias coverage — every spelling we accept must be rejected as primary
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "alias",
    [
        "uw",
        "UW",
        "Unusual_Whales",
        "unusualwhales",
        "unusual-whales",
        "Unusual Whales",
        " unusual_whales ",  # whitespace-padded
    ],
)
def test_uw_aliases_all_rejected_as_primary(alias: str) -> None:
    cfg = {
        "signal_id": "x",
        "primary_generator": alias,
    }
    with pytest.raises(ValidationError):
        validate_signal_config(cfg)


# ---------------------------------------------------------------------------
# Surrounding hygiene checks
# ---------------------------------------------------------------------------


def test_missing_signal_id_raises_validation_error() -> None:
    cfg = {"primary_generator": "ema_stack"}
    with pytest.raises(ValidationError):
        validate_signal_config(cfg)


def test_missing_primary_generator_raises_validation_error() -> None:
    cfg = {"signal_id": "x"}
    with pytest.raises(ValidationError):
        validate_signal_config(cfg)


def test_extra_fields_pass_through() -> None:
    """Production YAML carries many extra fields; the validator must allow them."""
    cfg = {
        "signal_id": "b3_capitulation_long",
        "primary_generator": "capitulation_intraday",
        "post_candidate_filters": ["unusual_whales"],
        "sizing": {"kelly_tier": "validated"},
        "risk": {"max_dd_bps": 200},
        "instrumentation": {"trace_sample_rate": 0.1},
    }
    result = validate_signal_config(cfg)
    assert result.signal_id == "b3_capitulation_long"
