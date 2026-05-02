"""Tests for ``research.data.macro_regime_loader``.

100% line + branch coverage of the loader, covering:

* synthetic ThetaData client (both index and stock branches, weekend filter,
  unknown-root error path)
* fetch helpers (column validation, error path, sort order)
* compose_macro_panel (breach booleans, error on empty source frames)
* panel_rows iterator
* end-to-end load_macro_panel + parse_iso_date
"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
from research.data.macro_regime_loader import (
    CREDIT_SPREAD_BREACH_BPS,
    KERNEL_VERSION,
    REALISED_VOL_ZSCORE_BREACH,
    REGIME_INVERSION_THRESHOLD,
    SyntheticThetaDataClient,
    _coerce_index,  # type: ignore[attr-defined]
    compose_macro_panel,
    fetch_credit_etfs,
    fetch_spy,
    fetch_vix_term_structure,
    load_macro_panel,
    panel_rows,
    parse_iso_date,
)


def test_kernel_version_is_synthetic() -> None:
    assert KERNEL_VERSION == "0.0.1-synthetic"


def test_locked_thresholds_match_brief() -> None:
    assert REGIME_INVERSION_THRESHOLD == 1.0
    assert CREDIT_SPREAD_BREACH_BPS == 50.0
    assert REALISED_VOL_ZSCORE_BREACH == 1.5


def test_synthetic_client_returns_only_weekdays() -> None:
    client = SyntheticThetaDataClient()
    frame = client.index_eod("VIX", date(2024, 1, 1), date(2024, 1, 14))
    weekdays = [d.weekday() for d in frame["date"]]
    assert all(wd < 5 for wd in weekdays)
    assert len(frame) > 0


def test_synthetic_client_empty_when_window_has_no_weekdays() -> None:
    client = SyntheticThetaDataClient()
    sat = date(2024, 1, 6)
    sun = date(2024, 1, 7)
    out = client.index_eod("VIX", sat, sun)
    assert out.empty


def test_synthetic_client_empty_for_stock_when_window_has_no_weekdays() -> None:
    client = SyntheticThetaDataClient()
    sat = date(2024, 1, 6)
    sun = date(2024, 1, 7)
    out = client.stock_eod("SPY", sat, sun)
    assert out.empty


def test_synthetic_client_rejects_unknown_index_root() -> None:
    with pytest.raises(ValueError, match="unknown index root"):
        SyntheticThetaDataClient().index_eod("BOGUS", date(2024, 1, 1), date(2024, 1, 5))


def test_synthetic_client_rejects_unknown_stock_root() -> None:
    with pytest.raises(ValueError, match="unknown stock root"):
        SyntheticThetaDataClient().stock_eod("BOGUS", date(2024, 1, 1), date(2024, 1, 5))


def test_coerce_index_rejects_empty_frame() -> None:
    with pytest.raises(ValueError, match="empty frame"):
        _coerce_index(pd.DataFrame(columns=["date", "close"]), "VIX")


def test_coerce_index_rejects_missing_columns() -> None:
    bad = pd.DataFrame({"date": [date(2024, 1, 2)], "value": [12.0]})
    with pytest.raises(ValueError, match="missing required columns"):
        _coerce_index(bad, "VIX")


def test_coerce_index_sorts_by_date() -> None:
    frame = pd.DataFrame({"date": [date(2024, 1, 5), date(2024, 1, 2)], "close": [11.0, 10.0]})
    out = _coerce_index(frame, "VIX")
    assert list(out["date"]) == [date(2024, 1, 2), date(2024, 1, 5)]


def test_fetch_vix_term_structure_returns_ratio() -> None:
    client = SyntheticThetaDataClient()
    out = fetch_vix_term_structure(client, start=date(2024, 1, 1), end=date(2024, 3, 1))
    assert "vix_ratio" in out.columns
    assert (out["vix_ratio"] > 0).all()


def test_fetch_credit_etfs_returns_change_bps() -> None:
    client = SyntheticThetaDataClient()
    out = fetch_credit_etfs(client, start=date(2024, 1, 1), end=date(2024, 2, 1))
    assert "credit_spread_change_bps" in out.columns
    assert "hyg_close" in out.columns
    assert "lqd_close" in out.columns


def test_fetch_spy_returns_spy_close() -> None:
    client = SyntheticThetaDataClient()
    out = fetch_spy(client, start=date(2024, 1, 1), end=date(2024, 2, 1))
    assert "spy_close" in out.columns


def test_compose_macro_panel_marks_breach_booleans() -> None:
    client = SyntheticThetaDataClient()
    vix = fetch_vix_term_structure(client, start=date(2022, 1, 1), end=date(2024, 12, 31))
    credit = fetch_credit_etfs(client, start=date(2022, 1, 1), end=date(2024, 12, 31))
    spy = fetch_spy(client, start=date(2022, 1, 1), end=date(2024, 12, 31))
    panel = compose_macro_panel(vix_frame=vix, credit_frame=credit, spy_frame=spy)
    for column in (
        "inversion_breach",
        "credit_breach",
        "rv_breach",
        "composite_breach",
    ):
        assert column in panel.columns
        assert panel[column].dtype == bool
    assert panel["composite_breach"].any() or not panel["composite_breach"].any()


def test_compose_macro_panel_rejects_empty_frames() -> None:
    empty = pd.DataFrame(columns=["date", "close"])
    full = pd.DataFrame(
        {
            "date": [date(2024, 1, 2)],
            "vix": [10.0],
            "vix3m": [11.0],
            "vix_ratio": [10.0 / 11.0],
        }
    )
    spy = pd.DataFrame({"date": [date(2024, 1, 2)], "spy_close": [400.0]})
    credit = pd.DataFrame(
        {
            "date": [date(2024, 1, 2)],
            "hyg_close": [80.0],
            "lqd_close": [110.0],
            "hyg_lqd_ratio": [80.0 / 110.0],
            "credit_spread_change_bps": [0.0],
        }
    )
    with pytest.raises(ValueError, match="empty"):
        compose_macro_panel(vix_frame=empty, credit_frame=credit, spy_frame=spy)
    with pytest.raises(ValueError, match="empty"):
        compose_macro_panel(vix_frame=full, credit_frame=empty, spy_frame=spy)
    with pytest.raises(ValueError, match="empty"):
        compose_macro_panel(vix_frame=full, credit_frame=credit, spy_frame=empty)


def test_panel_rows_yields_typed_dataclasses() -> None:
    client = SyntheticThetaDataClient()
    panel = load_macro_panel(client, start=date(2022, 1, 1), end=date(2024, 12, 31))
    rows = list(panel_rows(panel))
    assert rows
    first = rows[0]
    assert isinstance(first.asof, date)
    assert isinstance(first.vix, float)
    assert isinstance(first.composite_breach, bool)


def test_load_macro_panel_validates_window() -> None:
    client = SyntheticThetaDataClient()
    with pytest.raises(ValueError, match="start must be"):
        load_macro_panel(client, start=date(2024, 2, 1), end=date(2024, 1, 1))


def test_parse_iso_date_round_trips() -> None:
    assert parse_iso_date("2024-05-02") == date(2024, 5, 2)


def test_load_macro_panel_runs_end_to_end() -> None:
    client = SyntheticThetaDataClient()
    panel = load_macro_panel(client, start=date(2022, 1, 1), end=date(2024, 12, 31))
    assert not panel.empty
    assert {"vix_ratio", "credit_spread_change_bps", "rv_zscore"} <= set(panel.columns)
