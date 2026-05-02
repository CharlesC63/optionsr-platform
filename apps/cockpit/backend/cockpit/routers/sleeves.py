"""Sleeves router."""

from fastapi import APIRouter, Depends, HTTPException

from cockpit.auth import require_user
from cockpit.models import Sleeve, SleeveDetail
from cockpit.services.sleeves import get_sleeve_detail, list_sleeves

router = APIRouter(prefix="/api/sleeves", tags=["sleeves"])


@router.get("", response_model=list[Sleeve])
def get_sleeves(_user: dict = Depends(require_user)) -> list[Sleeve]:
    return list_sleeves()


@router.get("/{sleeve_id}", response_model=SleeveDetail)
def get_one(sleeve_id: str, _user: dict = Depends(require_user)) -> SleeveDetail:
    detail = get_sleeve_detail(sleeve_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"sleeve {sleeve_id} not found")
    return detail
