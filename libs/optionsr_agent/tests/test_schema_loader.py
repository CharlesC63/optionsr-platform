"""Tests for SchemaLoader — schema loading, validation, and error cases.

NOTE: The heartbeat.v1.json schema is owned by Quant-C and has been placed
in the schemas/ directory by the message-contracts deliverable.  Tests here
validate against the Quant-C schema format.

Required heartbeat fields: trace_id, schema_version, emitted_at, agent_id, status.
agent_id is an enum of the 7 known agent slugs.
"""

from __future__ import annotations

import json
import tempfile
import uuid
from pathlib import Path

import pytest
from optionsr_agent.exceptions import ContractValidationError
from optionsr_agent.schema_loader import SchemaLoader

# ---------------------------------------------------------------------------
# Helper: build a valid heartbeat payload for the Quant-C schema
# ---------------------------------------------------------------------------


def _valid_heartbeat() -> dict[str, object]:
    """Return a minimal payload conforming to heartbeat.v1.json."""
    return {
        "trace_id": str(uuid.uuid4()),
        "schema_version": 1,
        "emitted_at": "2024-01-01T00:00:00+00:00",
        "agent_id": "orchestrator",
        "status": "ok",
    }


class TestSchemaLoaderInitialisation:
    """SchemaLoader loads bundled schemas at startup."""

    def test_loads_heartbeat_v1(self, schema_loader: SchemaLoader) -> None:
        """The bundled heartbeat.v1.json schema is loaded by default."""
        known = schema_loader.known_schemas()
        assert ("heartbeat", 1) in known

    def test_known_schemas_returns_list(self, schema_loader: SchemaLoader) -> None:
        """known_schemas() returns a sorted list of tuples."""
        known = schema_loader.known_schemas()
        assert isinstance(known, list)
        assert all(isinstance(k, tuple) and len(k) == 2 for k in known)

    def test_empty_dir_produces_empty_registry(self) -> None:
        """A loader pointed at an empty directory has no schemas."""
        with tempfile.TemporaryDirectory() as tmpdir:
            loader = SchemaLoader(schemas_path=Path(tmpdir))
            assert loader.known_schemas() == []

    def test_nonexistent_dir_produces_empty_registry(self) -> None:
        """A loader pointed at a non-existent path does not raise."""
        loader = SchemaLoader(schemas_path=Path("/this/path/does/not/exist"))
        assert loader.known_schemas() == []

    def test_ignores_files_not_matching_pattern(self) -> None:
        """Files that don't match {type}.v{N}.json are silently ignored."""
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "README.md").write_text("ignore me")
            (Path(tmpdir) / "notaschema.json").write_text("{}")
            loader = SchemaLoader(schemas_path=Path(tmpdir))
            assert loader.known_schemas() == []


class TestSchemaLoaderValidation:
    """validate() accepts good payloads and rejects bad ones."""

    def test_valid_heartbeat_passes(self, schema_loader: SchemaLoader) -> None:
        """A fully valid heartbeat payload passes validation without error."""
        schema_loader.validate(
            "heartbeat",
            _valid_heartbeat(),
            schema_version=1,
        )

    def test_heartbeat_with_optional_field_passes(self, schema_loader: SchemaLoader) -> None:
        """A heartbeat with the optional build_version field also passes."""
        payload = {**_valid_heartbeat(), "build_version": "1.2.3"}
        schema_loader.validate("heartbeat", payload, schema_version=1)

    def test_heartbeat_with_last_activity_passes(self, schema_loader: SchemaLoader) -> None:
        """A heartbeat with optional last_activity_at field also passes."""
        payload = {**_valid_heartbeat(), "last_activity_at": "2024-01-01T00:00:00+00:00"}
        schema_loader.validate("heartbeat", payload, schema_version=1)

    def test_missing_required_field_raises(self, schema_loader: SchemaLoader) -> None:
        """Missing required fields raise ContractValidationError."""
        with pytest.raises(ContractValidationError) as exc_info:
            schema_loader.validate(
                "heartbeat",
                {
                    "agent_id": "orchestrator"
                },  # missing trace_id, schema_version, emitted_at, status
                schema_version=1,
            )
        assert exc_info.value.message_type == "heartbeat"
        assert exc_info.value.schema_version == 1

    def test_wrong_status_value_raises(self, schema_loader: SchemaLoader) -> None:
        """status field must be one of the enum values."""
        bad = {**_valid_heartbeat(), "status": "unknown-status"}
        with pytest.raises(ContractValidationError):
            schema_loader.validate("heartbeat", bad, schema_version=1)

    def test_agent_id_must_be_valid_enum(self, schema_loader: SchemaLoader) -> None:
        """agent_id must be one of the 7 known agent slugs."""
        bad = {**_valid_heartbeat(), "agent_id": "not-an-agent"}
        with pytest.raises(ContractValidationError):
            schema_loader.validate("heartbeat", bad, schema_version=1)

    def test_agent_id_must_be_string(self, schema_loader: SchemaLoader) -> None:
        """agent_id must be a string (not an integer)."""
        bad = {**_valid_heartbeat(), "agent_id": 12345}
        with pytest.raises(ContractValidationError):
            schema_loader.validate("heartbeat", bad, schema_version=1)

    def test_unknown_message_type_raises(self, schema_loader: SchemaLoader) -> None:
        """Validating an unknown message type raises ContractValidationError."""
        with pytest.raises(ContractValidationError) as exc_info:
            schema_loader.validate("no_such_type", {}, schema_version=1)
        assert "no_such_type" in exc_info.value.message

    def test_unknown_schema_version_raises(self, schema_loader: SchemaLoader) -> None:
        """Validating heartbeat with an unregistered version raises ContractValidationError."""
        with pytest.raises(ContractValidationError) as exc_info:
            schema_loader.validate(
                "heartbeat",
                _valid_heartbeat(),
                schema_version=99,
            )
        assert exc_info.value.schema_version == 99

    def test_rejects_malformed_payload(self, schema_loader: SchemaLoader) -> None:
        """A completely malformed payload raises ContractValidationError."""
        with pytest.raises(ContractValidationError):
            schema_loader.validate(
                "heartbeat",
                {"completely": "wrong"},
                schema_version=1,
            )

    def test_custom_schema_from_temp_dir(self) -> None:
        """SchemaLoader loads and validates custom schemas from a temp directory."""
        schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["name"],
            "properties": {"name": {"type": "string"}},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir)
            (path / "custom.v1.json").write_text(json.dumps(schema))
            loader = SchemaLoader(schemas_path=path)
            # valid
            loader.validate("custom", {"name": "hello"}, schema_version=1)
            # invalid
            with pytest.raises(ContractValidationError):
                loader.validate("custom", {"name": 999}, schema_version=1)

    def test_multiple_versions_independent(self) -> None:
        """Different versions of the same message type are independent."""
        schema_v1 = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["a"],
            "properties": {"a": {"type": "string"}},
        }
        schema_v2 = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["a", "b"],
            "properties": {
                "a": {"type": "string"},
                "b": {"type": "integer"},
            },
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir)
            (path / "msg.v1.json").write_text(json.dumps(schema_v1))
            (path / "msg.v2.json").write_text(json.dumps(schema_v2))
            loader = SchemaLoader(schemas_path=path)

            # v1 passes with just 'a'
            loader.validate("msg", {"a": "hello"}, schema_version=1)

            # v2 requires 'b' too
            with pytest.raises(ContractValidationError):
                loader.validate("msg", {"a": "hello"}, schema_version=2)

            # v2 passes when 'b' is present
            loader.validate("msg", {"a": "hello", "b": 42}, schema_version=2)
