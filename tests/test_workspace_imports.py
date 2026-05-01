"""Smoke-test that every workspace member package in [tool.uv.workspace] members
can be imported successfully.

This test covers the Step 0 foundation fix which added ``libs/optionsr_universe``
as a new workspace member (and the ``optionsr-universe`` source alias). If the
editable install is not wired correctly, the import will fail with ImportError.

The 18 workspace packages tested here correspond to the 18 entries in
pyproject.toml [tool.uv.workspace] members as of the Step 0 branch:

Libs (8):
  optionsr_core, optionsr_data, optionsr_bt, optionsr_backtest,
  optionsr_ml, optionsr_safety, optionsr_universe (*new*), optionsr_viz

Agents (7):
  optionsr_agent_orchestrator, optionsr_agent_regime,
  optionsr_agent_hypothesis, optionsr_agent_signal_research,
  optionsr_agent_risk, optionsr_agent_execution, optionsr_agent_monitor

Services (3):
  optionsr_service_visualization_spotgamma,
  optionsr_service_scanner_optionsr,
  optionsr_service_research_lab

All tests are deterministic and offline — no network required.
"""

from __future__ import annotations

import importlib

import pytest

# ---------------------------------------------------------------------------
# Parametrized import smoke tests
# ---------------------------------------------------------------------------

WORKSPACE_PACKAGES = [
    # Libs
    ("optionsr_core", "libs/optionsr_core"),
    ("optionsr_data", "libs/optionsr_data"),
    ("optionsr_bt", "libs/optionsr_bt"),
    ("optionsr_backtest", "libs/optionsr_backtest"),
    ("optionsr_ml", "libs/optionsr_ml"),
    ("optionsr_safety", "libs/optionsr_safety"),
    ("optionsr_universe", "libs/optionsr_universe"),  # NEW in Step 0
    ("optionsr_viz", "libs/optionsr_viz"),
    # Agents
    ("optionsr_agent_orchestrator", "agents/orchestrator"),
    ("optionsr_agent_regime", "agents/regime"),
    ("optionsr_agent_hypothesis", "agents/hypothesis"),
    ("optionsr_agent_signal_research", "agents/signal_research"),
    ("optionsr_agent_risk", "agents/risk"),
    ("optionsr_agent_execution", "agents/execution"),
    ("optionsr_agent_monitor", "agents/monitor"),
    # Services
    ("optionsr_service_visualization_spotgamma", "services/visualization_spotgamma"),
    ("optionsr_service_scanner_optionsr", "services/scanner_optionsr"),
    ("optionsr_service_research_lab", "services/research_lab"),
]

PACKAGE_IDS = [pkg for pkg, _ in WORKSPACE_PACKAGES]


@pytest.mark.parametrize("module_name,workspace_path", WORKSPACE_PACKAGES, ids=PACKAGE_IDS)
def test_workspace_package_importable(module_name: str, workspace_path: str) -> None:
    """Assert that ``import <module_name>`` succeeds without error.

    Failure modes caught:
    - Package not installed in the venv (missing editable install)
    - Broken __init__.py or top-level import error
    - Missing dependency that prevents import
    """
    try:
        mod = importlib.import_module(module_name)
    except ImportError as exc:
        pytest.fail(
            f"Could not import '{module_name}' (workspace member '{workspace_path}'): {exc}"
        )
    assert mod is not None, f"importlib returned None for '{module_name}'"


# ---------------------------------------------------------------------------
# Targeted test for the Step 0 addition: optionsr_universe
# ---------------------------------------------------------------------------


class TestOptionsrUniverseInstall:
    """Focused tests for the newly-added optionsr_universe package."""

    def test_importable(self) -> None:
        """Basic import must succeed — covers the workspace member addition."""
        mod = importlib.import_module("optionsr_universe")
        assert mod is not None

    def test_public_api_present(self) -> None:
        """Key public symbols should be importable from optionsr_universe."""
        from optionsr_universe import (  # noqa: F401
            UniverseBuilder,
            UniverseCandidate,
            UniverseConfig,
            UniverseSnapshot,
            load_config,
        )

    def test_has_version_or_name(self) -> None:
        """Package metadata should be accessible via importlib.metadata."""
        import importlib.metadata

        # The PyPI name is optionsr-universe (hyphenated)
        try:
            version = importlib.metadata.version("optionsr-universe")
            assert version, "version string should be non-empty"
        except importlib.metadata.PackageNotFoundError:
            pytest.fail(
                "optionsr-universe not found in importlib.metadata — "
                "editable install may be missing from the venv"
            )


# ---------------------------------------------------------------------------
# Count check — all 18 members present
# ---------------------------------------------------------------------------


def test_all_18_workspace_members_listed() -> None:
    """Guard against the parametrize list silently shrinking."""
    expected_count = 18
    assert len(WORKSPACE_PACKAGES) == expected_count, (
        f"Expected {expected_count} workspace packages in WORKSPACE_PACKAGES, "
        f"got {len(WORKSPACE_PACKAGES)}. Update this test when adding/removing members."
    )
