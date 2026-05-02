"""Hypothesis run service."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from cockpit.aws import dynamodb_resource
from cockpit.config import get_settings
from cockpit.models import HypothesisRun


def _clean(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return v


def _parse(item: dict[str, Any]) -> HypothesisRun:
    started = item.get("started_at")
    finished = item.get("finished_at")
    return HypothesisRun(
        run_id=str(item["run_id"]),
        started_at=datetime.fromisoformat(started)
        if isinstance(started, str)
        else datetime.now(timezone.utc),
        finished_at=datetime.fromisoformat(finished) if isinstance(finished, str) else None,
        status=str(item.get("status", "RUNNING")),  # type: ignore[arg-type]
        sleeves_touched=list(item.get("sleeves_touched", [])),
        params_changed=_clean(item.get("params_changed", {})) or {},
        gate_verdict=str(item.get("gate_verdict", "PENDING")),  # type: ignore[arg-type]
        pr_url=item.get("pr_url"),
    )


def list_hypothesis_runs(limit: int = 100) -> list[HypothesisRun]:
    table = dynamodb_resource().Table(get_settings().dynamodb_hypothesis_runs_table)
    items = table.scan().get("Items", [])
    runs = [_parse(i) for i in items]
    runs.sort(key=lambda r: r.started_at, reverse=True)
    return runs[:limit]


def latest_hypothesis_run() -> HypothesisRun | None:
    runs = list_hypothesis_runs(limit=1)
    return runs[0] if runs else None
