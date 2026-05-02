"""Health router."""

from fastapi import APIRouter, Depends

from cockpit.auth import require_user
from cockpit.models import HealthSummary
from cockpit.services import health

router = APIRouter(prefix="/api/health", tags=["health"])


@router.get("/system", response_model=HealthSummary)
def get_health(_user: dict = Depends(require_user)) -> HealthSummary:
    return HealthSummary(
        agents=health.heartbeats(),
        alarms=health.alarms(),
        broker_disconnects_24h=health.broker_disconnects_24h(),
        modal_queue_depth=health.modal_queue_depth(),
    )


@router.get("/live")
def get_live() -> dict[str, str]:
    return {"status": "ok"}
