"""Tests for shadow logger."""

from __future__ import annotations

from pathlib import Path

from optionsr_safety import ShadowLogger


def test_record_and_read_roundtrip(tmp_log_path: Path) -> None:
    logger = ShadowLogger(tmp_log_path)
    record = logger.record(
        sleeve="A",
        symbol="SPY",
        structure="long_call_debit_spread",
        proposed_size_usd=500.0,
        actual_size_usd=300.0,
        decision="executed",
        metadata={"confidence": 0.78},
    )
    assert record.sleeve == "A"
    assert record.symbol == "SPY"

    records = logger.read_all()
    assert len(records) == 1
    assert records[0].decision == "executed"
    assert records[0].metadata == {"confidence": 0.78}


def test_appends_multiple_records(tmp_log_path: Path) -> None:
    logger = ShadowLogger(tmp_log_path)
    for i in range(3):
        logger.record(
            sleeve="A",
            symbol=f"SYM{i}",
            structure="x",
            proposed_size_usd=100.0,
            actual_size_usd=100.0,
            decision="executed",
        )
    assert len(logger.read_all()) == 3


def test_read_missing_file_returns_empty(tmp_log_path: Path) -> None:
    logger = ShadowLogger(tmp_log_path)
    assert logger.read_all() == []


def test_creates_parent_directory(tmp_path: Path) -> None:
    nested = tmp_path / "sub" / "dir" / "shadow.jsonl"
    logger = ShadowLogger(nested)
    logger.record(
        sleeve="A",
        symbol="SPY",
        structure="x",
        proposed_size_usd=10.0,
        actual_size_usd=10.0,
        decision="executed",
    )
    assert nested.exists()


def test_metadata_defaults_to_empty(tmp_log_path: Path) -> None:
    logger = ShadowLogger(tmp_log_path)
    rec = logger.record(
        sleeve="A",
        symbol="SPY",
        structure="x",
        proposed_size_usd=10.0,
        actual_size_usd=10.0,
        decision="executed",
    )
    assert rec.metadata == {}


def test_skips_blank_lines_on_read(tmp_log_path: Path) -> None:
    logger = ShadowLogger(tmp_log_path)
    logger.record(
        sleeve="A",
        symbol="SPY",
        structure="x",
        proposed_size_usd=10.0,
        actual_size_usd=10.0,
        decision="executed",
    )
    # Inject blank line
    with tmp_log_path.open("a") as f:
        f.write("\n")
    assert len(logger.read_all()) == 1
