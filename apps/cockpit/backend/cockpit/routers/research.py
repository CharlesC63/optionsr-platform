"""Research artifact router."""

from fastapi import APIRouter, Depends, Query

from cockpit.auth import require_user
from cockpit.models import ResearchArtifact
from cockpit.services.research import list_artifacts, presign

router = APIRouter(prefix="/api/research", tags=["research"])


@router.get("", response_model=list[ResearchArtifact])
def get_artifacts(
    prefix: str = Query(default=""),
    _user: dict = Depends(require_user),
) -> list[ResearchArtifact]:
    return list_artifacts(prefix=prefix)


@router.get("/presign", response_model=dict[str, str])
def get_presigned(key: str, _user: dict = Depends(require_user)) -> dict[str, str]:
    return {"url": presign(key)}
