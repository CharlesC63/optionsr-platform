"""Orders router."""

from fastapi import APIRouter, Depends, Query

from cockpit.auth import require_user
from cockpit.models import Order
from cockpit.services.orders import list_orders

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.get("", response_model=list[Order])
def get_orders(
    limit: int = Query(default=200, ge=1, le=1000),
    _user: dict = Depends(require_user),
) -> list[Order]:
    return list_orders(limit=limit)
