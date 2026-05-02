"""Admin router — kill-switch, sleeve pause, position-flatten.

All endpoints stubbed and gated behind COCKPIT_FEATURE_FLAG_WRITES (default False).
Phase 4 will enable. Until then every call returns 503.
"""

from fastapi import APIRouter, Depends, HTTPException, status

from cockpit.auth import require_user
from cockpit.config import get_settings

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _require_writes_enabled() -> None:
    if not get_settings().feature_flag_writes:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="write actions disabled — feature flag off (Phase 4 enables)",
        )


@router.post("/kill-switch")
def kill_switch(_user: dict = Depends(require_user)) -> dict[str, str]:
    _require_writes_enabled()
    return {"action": "kill-switch", "status": "queued"}


@router.post("/flatten-position/{position_id}")
def flatten_position(position_id: str, _user: dict = Depends(require_user)) -> dict[str, str]:
    _require_writes_enabled()
    return {"action": "flatten", "position_id": position_id, "status": "queued"}


@router.post("/sleeves/{sleeve_id}/pause")
def pause_sleeve(sleeve_id: str, _user: dict = Depends(require_user)) -> dict[str, str]:
    _require_writes_enabled()
    return {"action": "pause", "sleeve_id": sleeve_id, "status": "queued"}
