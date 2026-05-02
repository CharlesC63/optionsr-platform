"""Positions router."""

from fastapi import APIRouter, Depends

from cockpit.auth import require_user
from cockpit.models import Position
from cockpit.services.positions import list_positions

router = APIRouter(prefix="/api/positions", tags=["positions"])


@router.get("", response_model=list[Position])
def get_positions(_user: dict = Depends(require_user)) -> list[Position]:
    return list_positions()
