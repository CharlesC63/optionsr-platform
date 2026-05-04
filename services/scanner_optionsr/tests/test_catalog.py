"""Catalog endpoint + base scanner contract tests."""

from __future__ import annotations

from optionsr_service_scanner_optionsr.scanners import REGISTRY
from optionsr_service_scanner_optionsr.scanners.base import (
    ScanContext,
    Scanner,
    catalog_entry,
)

EXPECTED_IDS = {
    "gex_compression",
    "unusual_flow",
    "iv_rank_high",
    "iv_rank_low",
    "dark_pool_concentration",
    "term_structure_inversion",
    "regime_aligned",
    "earnings_drift",
}


def test_registry_holds_eight_scanners() -> None:
    assert set(REGISTRY.keys()) == EXPECTED_IDS


def test_every_scanner_satisfies_protocol() -> None:
    for sid, scanner in REGISTRY.items():
        assert isinstance(scanner, Scanner), f"{sid} does not satisfy Scanner protocol"
        # Required class attributes.
        assert isinstance(scanner.id, str) and scanner.id == sid
        assert isinstance(scanner.title, str) and scanner.title
        assert isinstance(scanner.thesis, str) and len(scanner.thesis) > 20
        assert isinstance(scanner.data_dependencies, tuple) and scanner.data_dependencies


def test_catalog_endpoint_lists_eight(app_client_factory, empty_handler) -> None:
    client = app_client_factory(empty_handler, empty_handler)
    response = client.get("/scanners")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "scanner_optionsr"
    ids = {entry["id"] for entry in body["scanners"]}
    assert ids == EXPECTED_IDS
    # Catalog is sorted by id for deterministic UIs.
    rendered = [entry["id"] for entry in body["scanners"]]
    assert rendered == sorted(rendered)
    # Every entry carries thesis + data_dependencies.
    for entry in body["scanners"]:
        assert entry["thesis"]
        assert entry["data_dependencies"]


def test_scans_alias_returns_same_payload(app_client_factory, empty_handler) -> None:
    client = app_client_factory(empty_handler, empty_handler)
    a = client.get("/scanners").json()
    b = client.get("/scans").json()
    assert a == b


def test_unknown_scanner_returns_404(app_client_factory, empty_handler) -> None:
    client = app_client_factory(empty_handler, empty_handler)
    response = client.get("/scanners/does_not_exist")
    assert response.status_code == 404


def test_run_endpoint_envelope_for_empty_upstream(app_client_factory, empty_handler) -> None:
    client = app_client_factory(empty_handler, empty_handler)
    for sid in EXPECTED_IDS:
        response = client.get(f"/scanners/{sid}")
        assert response.status_code == 200, sid
        body = response.json()
        assert body["scanner_id"] == sid
        assert body["title"]
        assert body["thesis"]
        assert "rows" in body
        assert isinstance(body["rows"], list)
        # Empty upstream -> empty rows.
        assert body["rows"] == []


def test_catalog_entry_helper_round_trips() -> None:
    for scanner in REGISTRY.values():
        entry = catalog_entry(scanner)
        assert entry.id == scanner.id
        assert entry.title == scanner.title
        assert entry.thesis == scanner.thesis


def test_register_rejects_duplicates() -> None:
    """Re-registering the same id must raise; the decorator is idempotent only by name."""
    from optionsr_service_scanner_optionsr.scanners.base import register

    class _Dup:
        id = "gex_compression"
        title = "dup"
        thesis = "duplicate of an existing scanner — should fail"
        data_dependencies = ("none",)
        param_spec = ()

        async def run(self, ctx: ScanContext):
            return []

    try:
        register(_Dup)
    except ValueError as exc:
        assert "duplicate scanner id" in str(exc)
    else:
        raise AssertionError("expected ValueError for duplicate scanner id")
