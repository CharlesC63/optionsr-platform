"""Scanner protocol + global registry.

A *scanner* is a deterministic ranking function over a fixed (or
parametrised) ticker universe under a stated thesis. Each scanner ships
its data dependencies as a ``list[str]`` so the catalog can expose
them; the ranking math lives in ``run()`` and is documented in the
module docstring with a pointer to master plan §5.8.

Determinism is required: given identical upstream data, a scanner must
return identical rows in identical order. No ``time.time()``, no RNG
without an explicit seed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol, runtime_checkable

from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_scanner_optionsr.data.massive_benzinga import (
    MassiveBenzingaClient,
)
from optionsr_service_scanner_optionsr.schemas import (
    CatalogEntry,
    ParamSpec,
    ScanResult,
)


@dataclass(frozen=True)
class ScanContext:
    """Per-request execution context handed to every scanner."""

    universe: tuple[str, ...]
    uw: UnusualWhalesClient
    benzinga: MassiveBenzingaClient
    params: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Scanner(Protocol):
    """The shape every scanner module must implement."""

    id: ClassVar[str]
    title: ClassVar[str]
    thesis: ClassVar[str]
    data_dependencies: ClassVar[tuple[str, ...]]
    param_spec: ClassVar[tuple[ParamSpec, ...]]

    async def run(self, ctx: ScanContext) -> list[ScanResult]: ...


REGISTRY: dict[str, Scanner] = {}


def register(scanner: type[Scanner]) -> type[Scanner]:
    """Decorator: instantiate ``scanner`` and add it to :data:`REGISTRY`.

    Usage::

        @register
        class MyScanner:
            id = "my_scanner"
            ...
    """
    instance = scanner()
    if instance.id in REGISTRY:
        raise ValueError(f"duplicate scanner id: {instance.id}")
    REGISTRY[instance.id] = instance
    return scanner


def catalog_entry(scanner: Scanner) -> CatalogEntry:
    """Project a registered scanner into its :class:`CatalogEntry`."""
    return CatalogEntry(
        id=scanner.id,
        title=scanner.title,
        thesis=scanner.thesis,
        data_dependencies=list(scanner.data_dependencies),
        params=list(scanner.param_spec),
    )
