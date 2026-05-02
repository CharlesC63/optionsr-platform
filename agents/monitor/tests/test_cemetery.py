"""Tests for CemeteryWriter."""

from __future__ import annotations

import datetime

import pytest
from monitor.cemetery import CemeteryEntry, CemeteryWriter, _compute_moratorium_date


class TestComputeMoratoriumDate:
    def test_moratorium_is_roughly_one_year_out(self) -> None:
        today = datetime.date(2026, 5, 1)
        moratorium = _compute_moratorium_date(today)
        delta = moratorium - today
        assert delta.days == 365

    def test_moratorium_greater_than_retirement(self) -> None:
        today = datetime.date.today()
        moratorium = _compute_moratorium_date(today)
        assert moratorium > today


class TestCemeteryEntry:
    def test_entry_builds_schema_payload(self) -> None:
        entry = CemeteryEntry(
            signal_id="sig-ema-001",
            sleeve_id="sleeve-A",
            retirement_date=datetime.date(2026, 5, 1),
            retirement_reason="CUSUM step-change alarm",
            triggering_detector="cusum",
            final_sharpe_252d="0.1200",
            total_live_trades=150,
            total_pnl="1234.5678",
            final_kelly_tier="research",
        )
        payload = entry.to_schema_payload(trace_id="00000000-0000-0000-0000-000000000001")
        required = {
            "trace_id",
            "schema_version",
            "emitted_at",
            "signal_id",
            "sleeve_id",
            "retirement_date",
            "retirement_reason",
            "moratorium_until_date",
            "triggering_detector",
            "s3_certificate_path",
        }
        for field in required:
            assert field in payload, f"Missing: {field}"
        assert payload["schema_version"] == 1
        assert payload["signal_id"] == "sig-ema-001"
        assert "optionsr-cemetery" in payload["s3_certificate_path"]

    def test_entry_death_certificate_contains_cause(self) -> None:
        entry = CemeteryEntry(
            signal_id="sig-001",
            sleeve_id="sleeve-A",
            retirement_date=datetime.date(2026, 5, 1),
            retirement_reason="Edge lost via SPRT",
            triggering_detector="sprt",
        )
        cert = entry.to_death_certificate()
        assert cert["cause_of_death"] == "sprt"
        assert cert["signal_id"] == "sig-001"
        assert "moratorium_until_date" in cert

    def test_moratorium_until_computed_from_retirement(self) -> None:
        entry = CemeteryEntry(
            signal_id="sig-002",
            sleeve_id="sleeve-B",
            retirement_date=datetime.date(2026, 5, 1),
            retirement_reason="Test",
            triggering_detector="manual",
        )
        assert entry.moratorium_until_date > entry.retirement_date

    def test_s3_path_contains_signal_id(self) -> None:
        entry = CemeteryEntry(
            signal_id="unique-signal-xyz",
            sleeve_id="sleeve-A",
            retirement_date=datetime.date.today(),
            retirement_reason="Test",
            triggering_detector="manual",
        )
        assert "unique-signal-xyz" in entry.s3_certificate_path


class TestCemeteryWriter:
    @pytest.mark.asyncio
    async def test_retire_creates_entry(self, cemetery_writer: CemeteryWriter) -> None:
        entry = await cemetery_writer.retire_signal(
            signal_id="sig-retire-001",
            sleeve_id="sleeve-A",
            retirement_reason="Test retirement",
            triggering_detector="manual",
        )
        assert entry.signal_id == "sig-retire-001"
        assert entry.sleeve_id == "sleeve-A"

    @pytest.mark.asyncio
    async def test_get_entry_after_retire(self, cemetery_writer: CemeteryWriter) -> None:
        await cemetery_writer.retire_signal(
            signal_id="sig-retire-002",
            sleeve_id="sleeve-B",
            retirement_reason="CUSUM",
            triggering_detector="cusum",
        )
        entry = cemetery_writer.get_entry("sig-retire-002")
        assert entry is not None
        assert entry.triggering_detector == "cusum"

    @pytest.mark.asyncio
    async def test_under_moratorium_immediately_after_retire(
        self, cemetery_writer: CemeteryWriter
    ) -> None:
        await cemetery_writer.retire_signal(
            signal_id="sig-morat-001",
            sleeve_id="sleeve-C",
            retirement_reason="Test",
            triggering_detector="sprt",
        )
        assert await cemetery_writer.is_under_moratorium("sig-morat-001")

    @pytest.mark.asyncio
    async def test_not_under_moratorium_for_unknown_signal(
        self, cemetery_writer: CemeteryWriter
    ) -> None:
        result = await cemetery_writer.is_under_moratorium("never-retired-signal")
        assert result is False

    @pytest.mark.asyncio
    async def test_list_entries_empty_initially(self, cemetery_writer: CemeteryWriter) -> None:
        entries = cemetery_writer.list_entries()
        assert entries == []

    @pytest.mark.asyncio
    async def test_list_entries_after_retirement(self, cemetery_writer: CemeteryWriter) -> None:
        await cemetery_writer.retire_signal(
            signal_id="sig-list-001",
            sleeve_id="sleeve-A",
            retirement_reason="Test",
            triggering_detector="velocity_kill",
        )
        await cemetery_writer.retire_signal(
            signal_id="sig-list-002",
            sleeve_id="sleeve-B",
            retirement_reason="Test",
            triggering_detector="capacity_kill",
        )
        entries = cemetery_writer.list_entries()
        assert len(entries) == 2
        signal_ids = {e.signal_id for e in entries}
        assert "sig-list-001" in signal_ids
        assert "sig-list-002" in signal_ids

    @pytest.mark.asyncio
    async def test_retire_with_optional_fields(self, cemetery_writer: CemeteryWriter) -> None:
        entry = await cemetery_writer.retire_signal(
            signal_id="sig-opt-001",
            sleeve_id="sleeve-A",
            retirement_reason="Rolling Sharpe collapse",
            triggering_detector="rolling_sharpe_63d",
            final_sharpe_252d="0.0800",
            total_live_trades=200,
            total_pnl="5000.0000",
            final_kelly_tier="validated",
        )
        assert entry.final_sharpe_252d == "0.0800"
        assert entry.total_live_trades == 200
        assert entry.total_pnl == "5000.0000"
        assert entry.final_kelly_tier == "validated"

    @pytest.mark.asyncio
    async def test_moratorium_check_falls_back_to_redis(
        self, cemetery_writer: CemeteryWriter
    ) -> None:
        """is_under_moratorium should check Redis when not in memory."""
        # Retire directly into Redis (bypass in-memory state)
        await cemetery_writer.retire_signal(
            signal_id="sig-redis-001",
            sleeve_id="sleeve-A",
            retirement_reason="Test",
            triggering_detector="manual",
        )
        # Create a new writer with the same Redis but empty in-memory state
        writer2 = CemeteryWriter(redis_client=cemetery_writer._redis)
        result = await writer2.is_under_moratorium("sig-redis-001")
        assert result is True
