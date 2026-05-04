"""Response models shared across all scanners.

Kept deliberately flat: every scanner returns ``list[ScanResult]`` plus
a small envelope so the cockpit M14 view can render rows uniformly
without per-scanner branching.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class ScanResult(BaseModel):
    """One ranked row in a scanner's result set.

    ``score`` is a unitless monotone-better-when-larger quantity. Each
    scanner documents its own scale in the module docstring.
    ``score_breakdown`` carries the human-readable components that built
    ``score`` so the cockpit can show *why* a row ranked where it did.
    """

    rank: int = Field(ge=1, description="1-based rank within this scan, lowest = best")
    ticker: str = Field(min_length=1, max_length=12)
    score: float
    score_breakdown: dict[str, float] = Field(default_factory=dict)
    as_of_ts: datetime
    links: dict[str, str] = Field(
        default_factory=dict,
        description="Optional cross-links — e.g. {'gex_panel': '/panels/m01?ticker=SPY'}",
    )


class ParamSpec(BaseModel):
    """Catalog-side description of one scanner parameter."""

    name: str
    type: str  # "int" | "float" | "str" | "bool"
    default: Any = None
    description: str = ""


class CatalogEntry(BaseModel):
    """One scanner in the catalog."""

    id: str
    title: str
    thesis: str
    data_dependencies: list[str] = Field(default_factory=list)
    params: list[ParamSpec] = Field(default_factory=list)


class CatalogResponse(BaseModel):
    """Wrapper around the full scanner catalog."""

    service: str = "scanner_optionsr"
    scanners: list[CatalogEntry]


class ScanResponse(BaseModel):
    """Envelope for a single scanner run."""

    scanner_id: str
    title: str
    thesis: str
    generated_at: datetime
    rows: list[ScanResult]
    meta: dict[str, Any] = Field(default_factory=dict)
