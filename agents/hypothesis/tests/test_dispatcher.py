"""Unit tests for :mod:`hypothesis.dispatcher`.

Coverage:
- Regime → applicable scanner mapping (wildcards + exact match).
- Paused / retired sleeves are excluded.
- Per-sleeve truncation + WARN when over ``per_sleeve_max_candidates``.
- Foreign-sleeve candidate is rejected (the scanner that emitted it).
- Failing scanner is logged + skipped without aborting the whole dispatch.
- Cross-sleeve global re-rank by (ev, p_win) descending.
- Stable order across same-regime scanners (sort by sleeve_id).
- Empty applicable set short-circuits cleanly.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from optionsr_hypothesis.candidates import Candidate, fmt_decimal
from optionsr_hypothesis.dispatcher import Dispatcher, collect_universe
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
)

UTC = datetime.UTC


def _state(
    trend: str = "neutral",
    vol: str = "normal",
    breadth: str = "neutral",
    gex: str = "neutral",
    universe: tuple[str, ...] = ("SPY",),
) -> MarketState:
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=universe,
        regime=RegimeBands(trend=trend, vol_level=vol, breadth=breadth, gex=gex),
        aum=100_000.0,
    )


def _make_candidate(sleeve_id: str, ev: float, p_win: float, rank: int = 1) -> Candidate:
    return Candidate(
        trade_id=uuid.uuid5(uuid.NAMESPACE_OID, f"{sleeve_id}|{ev}|{p_win}|{rank}"),
        signal_id=f"{sleeve_id.lower()}-001",
        sleeve_id=sleeve_id,
        underlying="SPY",
        strategy_type="debit_spread",
        expected_ev_per_dollar=fmt_decimal(ev),
        p_win_base=fmt_decimal(p_win),
        ensemble_score="11.0000",
        rank=rank,
    )


# ---------------------------------------------------------------------------
# applicable() — regime gating
# ---------------------------------------------------------------------------


def test_applicable_returns_only_matching_scanners(fake_scanner_factory):
    bull_only = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="bull", vol_level="any", breadth="any", gex="any"),),
        candidates=(_make_candidate("A", 0.10, 0.6),),
    )
    bear_only = fake_scanner_factory(
        sleeve_id="A2",
        regimes=(RegimeBands(trend="bear", vol_level="any", breadth="any", gex="any"),),
        candidates=(_make_candidate("A2", 0.08, 0.55),),
    )
    disp = Dispatcher(scanners={"A": bull_only, "A2": bear_only})
    out = disp.applicable(_state(trend="bull"))
    ids = [s.id for s in out]
    assert ids == ["A"]


def test_applicable_uses_any_wildcard_on_axis(fake_scanner_factory):
    scanner = fake_scanner_factory(
        sleeve_id="X",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
    )
    disp = Dispatcher(scanners={"X": scanner})
    assert [s.id for s in disp.applicable(_state(trend="bull"))] == ["X"]
    assert [s.id for s in disp.applicable(_state(trend="bear"))] == ["X"]
    assert [s.id for s in disp.applicable(_state(vol="extreme"))] == ["X"]


def test_applicable_skips_scanner_with_empty_regime_list(fake_scanner_factory):
    scanner = fake_scanner_factory(sleeve_id="DORMANT", regimes=())
    disp = Dispatcher(scanners={"DORMANT": scanner})
    assert disp.applicable(_state()) == []


def test_applicable_orders_results_by_sleeve_id(fake_scanner_factory):
    """Determinism: replays must produce identical applicable lists."""
    scanners = {
        sid: fake_scanner_factory(
            sleeve_id=sid,
            regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        )
        for sid in ("ZZ", "AA", "MM")
    }
    disp = Dispatcher(scanners=scanners)
    ids = [s.id for s in disp.applicable(_state())]
    assert ids == ["AA", "MM", "ZZ"]


# ---------------------------------------------------------------------------
# Paused / retired exclusion
# ---------------------------------------------------------------------------


def test_paused_sleeve_excluded_from_applicable(fake_scanner_factory):
    scanner = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
    )
    disp = Dispatcher(scanners={"A": scanner})
    disp.set_sleeve_status("A", "paused")
    assert disp.applicable(_state()) == []


def test_retired_sleeve_excluded_from_applicable(fake_scanner_factory):
    scanner = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
    )
    disp = Dispatcher(scanners={"A": scanner})
    disp.set_sleeve_status("A", "retired")
    assert disp.applicable(_state()) == []


def test_set_sleeve_status_rejects_unknown_value(fake_scanner_factory):
    scanner = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
    )
    disp = Dispatcher(scanners={"A": scanner})
    with pytest.raises(ValueError, match="unknown sleeve status"):
        disp.set_sleeve_status("A", "wibble")


def test_resume_sleeve_after_pause_re_enables(fake_scanner_factory):
    scanner = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
    )
    disp = Dispatcher(scanners={"A": scanner})
    disp.set_sleeve_status("A", "paused")
    assert disp.applicable(_state()) == []
    disp.set_sleeve_status("A", "active")
    assert [s.id for s in disp.applicable(_state())] == ["A"]


def test_default_sleeve_status_is_active(fake_scanner_factory):
    scanner = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
    )
    disp = Dispatcher(scanners={"A": scanner})
    assert disp.is_sleeve_enabled("A") is True
    assert disp.is_sleeve_enabled("Z-not-registered") is True  # default active


# ---------------------------------------------------------------------------
# dispatch() — collection + truncation + foreign-sleeve guard
# ---------------------------------------------------------------------------


def test_dispatch_collects_candidates_from_all_applicable(fake_scanner_factory):
    s1 = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="bull", vol_level="any", breadth="any", gex="any"),),
        candidates=(_make_candidate("A", 0.10, 0.6),),
    )
    s2 = fake_scanner_factory(
        sleeve_id="MR",
        regimes=(RegimeBands(trend="bull", vol_level="any", breadth="any", gex="any"),),
        candidates=(_make_candidate("MR", 0.08, 0.55),),
    )
    disp = Dispatcher(scanners={"A": s1, "MR": s2})
    cands, _ = disp.dispatch(_state(trend="bull"))
    assert sorted(c.sleeve_id for c in cands) == ["A", "MR"]


def test_dispatch_truncates_per_sleeve_overflow(fake_scanner_factory, caplog):
    too_many = tuple(_make_candidate("A", 0.05, 0.55, rank=i + 1) for i in range(30))
    s = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        candidates=too_many,
    )
    disp = Dispatcher(scanners={"A": s}, per_sleeve_max_candidates=10)
    with caplog.at_level("WARNING"):
        cands, _ = disp.dispatch(_state())
    assert len(cands) == 10
    assert any("sleeve_emitted_more_than_max" in rec.message for rec in caplog.records)


def test_dispatch_drops_foreign_candidate_within_scanner(fake_scanner_factory, caplog):
    """A scanner that emits a candidate with mismatched sleeve_id is dropped."""
    foreign = _make_candidate("MR", 0.10, 0.6)  # but emitted by scanner A
    s = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        candidates=(foreign,),
    )
    disp = Dispatcher(scanners={"A": s})
    with caplog.at_level("WARNING"):
        cands, _ = disp.dispatch(_state())
    assert cands == []
    assert any("sleeve_emitted_foreign_candidate" in rec.message for rec in caplog.records)


def test_dispatch_failing_scanner_is_skipped_not_fatal(fake_scanner_factory, caplog):
    boom = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        raises=RuntimeError,
    )
    ok = fake_scanner_factory(
        sleeve_id="MR",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        candidates=(_make_candidate("MR", 0.07, 0.55),),
    )
    disp = Dispatcher(scanners={"A": boom, "MR": ok})
    with caplog.at_level("ERROR"):
        cands, _ = disp.dispatch(_state())
    assert [c.sleeve_id for c in cands] == ["MR"]
    assert any("sleeve_scanner_failed" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# Global re-rank
# ---------------------------------------------------------------------------


def test_dispatch_reranks_globally_by_ev_then_p_win(fake_scanner_factory):
    low_ev = _make_candidate("A", 0.05, 0.65, rank=1)
    high_ev = _make_candidate("MR", 0.20, 0.60, rank=1)
    mid_ev = _make_candidate("D", 0.10, 0.70, rank=1)
    a = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        candidates=(low_ev,),
    )
    mr = fake_scanner_factory(
        sleeve_id="MR",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        candidates=(high_ev,),
    )
    d = fake_scanner_factory(
        sleeve_id="D",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        candidates=(mid_ev,),
    )
    disp = Dispatcher(scanners={"A": a, "MR": mr, "D": d})
    cands, _ = disp.dispatch(_state())
    assert [c.sleeve_id for c in cands] == ["MR", "D", "A"]
    assert [c.rank for c in cands] == [1, 2, 3]


def test_dispatch_breaks_tie_by_p_win(fake_scanner_factory):
    a = _make_candidate("A", 0.10, 0.65)
    b = _make_candidate("MR", 0.10, 0.55)  # same EV, lower p_win
    sa = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        candidates=(a,),
    )
    sm = fake_scanner_factory(
        sleeve_id="MR",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        candidates=(b,),
    )
    disp = Dispatcher(scanners={"A": sa, "MR": sm})
    cands, _ = disp.dispatch(_state())
    assert [c.sleeve_id for c in cands] == ["A", "MR"]


# ---------------------------------------------------------------------------
# Research request collection
# ---------------------------------------------------------------------------


def test_dispatch_collects_research_requests(fake_scanner_factory):
    req = SleeveResearchRequest(
        sleeve_id="A",
        underlying="SPY",
        scanner_finding_type="unusual_ensemble_score",
        summary="huge ensemble",
        evidence={"score": 19.0},
    )
    s = fake_scanner_factory(
        sleeve_id="A",
        regimes=(RegimeBands(trend="any", vol_level="any", breadth="any", gex="any"),),
        candidates=(_make_candidate("A", 0.10, 0.6),),
        research_requests=(req,),
    )
    disp = Dispatcher(scanners={"A": s})
    cands, reqs = disp.dispatch(_state())
    assert len(cands) == 1
    assert len(reqs) == 1
    assert reqs[0].scanner_finding_type == "unusual_ensemble_score"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_collect_universe_helper(fake_scanner_factory):
    a = fake_scanner_factory(sleeve_id="A", regimes=())
    z = fake_scanner_factory(sleeve_id="Z", regimes=())
    assert collect_universe([z, a]) == ["A", "Z"]


def test_dispatcher_exposes_scanners_readonly(fake_scanner_factory):
    s = fake_scanner_factory(sleeve_id="A", regimes=())
    disp = Dispatcher(scanners={"A": s})
    assert "A" in disp.scanners
    assert disp.scanners["A"] is s
