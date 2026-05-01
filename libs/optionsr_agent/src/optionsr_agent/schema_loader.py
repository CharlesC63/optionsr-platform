"""JSON schema loader and validator for OptionsR inter-agent message contracts.

Schemas live at ``libs/optionsr_agent/src/optionsr_agent/schemas/`` and are
named ``{message_type}.v{schema_version}.json``.  At import time the loader
scans the schemas directory and builds an in-memory registry.

Real contract schemas are owned by Quant-C (agent_message_contracts
deliverable). This module ships with a single placeholder ``heartbeat.v1``
schema so tests can run without Quant-C's output.

Usage::

    from optionsr_agent.schema_loader import SchemaLoader

    loader = SchemaLoader()
    loader.validate("heartbeat", {"agent_id": "orchestrator", ...}, schema_version=1)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import jsonschema
import jsonschema.exceptions

from optionsr_agent.exceptions import ContractValidationError

# Pattern: "{message_type}.v{version}.json"
_SCHEMA_FILENAME_RE = re.compile(r"^(?P<msg_type>[a-z_]+)\.v(?P<version>\d+)\.json$")


class SchemaLoader:
    """Loads and caches JSON schemas for message contract validation.

    Schemas are loaded eagerly from the ``schemas/`` sub-package at construction
    time.  All public methods are synchronous and thread-safe (read-only after
    construction).

    Attributes:
        _registry: Mapping of ``(message_type, schema_version)`` → compiled
            jsonschema validator.
    """

    def __init__(self, schemas_path: Path | None = None) -> None:
        """Load all schemas from the schemas directory.

        Args:
            schemas_path: Optional override for the schemas directory path.
                Defaults to the ``schemas/`` sub-package bundled with this
                library.  Tests may pass a temporary directory.
        """
        if schemas_path is None:
            # Locate the schemas/ directory relative to this file
            schemas_path = Path(__file__).parent / "schemas"

        self._registry: dict[tuple[str, int], jsonschema.Validator] = {}
        self._load_from_directory(schemas_path)

    def _load_from_directory(self, directory: Path) -> None:
        """Scan *directory* and register all matching schema files.

        Args:
            directory: Filesystem path to the directory containing
                ``{message_type}.v{N}.json`` files.
        """
        if not directory.is_dir():
            return

        for schema_file in directory.glob("*.json"):
            match = _SCHEMA_FILENAME_RE.match(schema_file.name)
            if not match:
                continue
            msg_type = match.group("msg_type")
            version = int(match.group("version"))
            raw = json.loads(schema_file.read_text(encoding="utf-8"))
            validator_cls = jsonschema.validators.validator_for(raw)
            validator_cls.check_schema(raw)
            validator = validator_cls(raw)
            self._registry[(msg_type, version)] = validator
            # Wave-4 F-J-03 fix: when a schema's body declares
            # ``schema_version.enum = [N, M, ...]``, also register the
            # validator under each of those versions so callers can pass
            # ``schema_version=M`` and have the audit ledger row's version
            # column match the on-the-wire payload version.
            sv_prop = (raw.get("properties", {}) or {}).get("schema_version", {})
            for enum_value in sv_prop.get("enum", []) or []:
                if isinstance(enum_value, int):
                    self._registry.setdefault((msg_type, enum_value), validator)

    def known_schemas(self) -> list[tuple[str, int]]:
        """Return a sorted list of all registered (message_type, version) pairs.

        Returns:
            Sorted list of ``(message_type, schema_version)`` tuples.
        """
        return sorted(self._registry.keys())

    def validate(
        self,
        message_type: str,
        payload: dict[str, Any],
        schema_version: int = 1,
    ) -> None:
        """Validate *payload* against the schema for *message_type* v*schema_version*.

        Args:
            message_type: Message type key, e.g. ``"heartbeat"``.
            payload: The decoded JSON payload dict to validate.
            schema_version: Integer schema version to validate against.

        Raises:
            ContractValidationError: If *payload* does not conform to the
                schema, or if the ``(message_type, schema_version)`` pair is
                unknown.
        """
        key = (message_type, schema_version)
        if key not in self._registry:
            raise ContractValidationError(
                message_type=message_type,
                schema_version=schema_version,
                detail=(
                    f"No schema registered for ({message_type!r}, v{schema_version}). "
                    f"Known schemas: {self.known_schemas()}"
                ),
            )

        validator = self._registry[key]
        errors = list(validator.iter_errors(payload))
        if errors:
            # Surface the most-specific (deepest) error first
            best = jsonschema.exceptions.best_match(errors)
            raise ContractValidationError(
                message_type=message_type,
                schema_version=schema_version,
                detail=best.message,
            )
