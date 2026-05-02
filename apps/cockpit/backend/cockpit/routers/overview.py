"""Overview router."""

from fastapi import APIRouter, Depends

from cockpit.auth import require_user
from cockpit.models import Overview
from cockpit.services.overview import build_overview

router = APIRouter(prefix="/api/overview", tags=["overview"])


@router.get("", response_model=Overview)
def get_overview(_user: dict = Depends(require_user)) -> Overview:
    return build_overview()
