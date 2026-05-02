"""Hypothesis runs router."""

from fastapi import APIRouter, Depends, Query

from cockpit.auth import require_user
from cockpit.models import HypothesisRun
from cockpit.services.hypothesis import list_hypothesis_runs

router = APIRouter(prefix="/api/hypothesis", tags=["hypothesis"])


@router.get("", response_model=list[HypothesisRun])
def get_hypothesis_runs(
    limit: int = Query(default=100, ge=1, le=500),
    _user: dict = Depends(require_user),
) -> list[HypothesisRun]:
    return list_hypothesis_runs(limit=limit)
