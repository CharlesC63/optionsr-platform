"""Tests for kill-switch CLI."""

from __future__ import annotations

from optionsr_safety.cli import kill_switch_main


def test_cli_requires_confirm(capsys) -> None:
    rc = kill_switch_main(["--reason", "test"])
    assert rc == 2
    captured = capsys.readouterr()
    assert "NOT triggered" in captured.err


def test_cli_with_confirm_invokes(capsys) -> None:
    rc = kill_switch_main(["--reason", "manual stop", "--confirm"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "kill switch invoked" in captured.out
    assert "manual stop" in captured.out
