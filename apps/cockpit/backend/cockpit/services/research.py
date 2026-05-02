"""Research artifact service — S3 listing with presigned URLs."""

import re
from typing import Any

from cockpit.aws import s3_client
from cockpit.config import get_settings
from cockpit.models import ResearchArtifact

SLEEVE_PREFIX_RE = re.compile(r"^sleeves/([A-Za-z0-9]+)/|^([A-Za-z0-9]+)/")


def _sleeve_from_key(key: str) -> str | None:
    m = SLEEVE_PREFIX_RE.match(key)
    if not m:
        return None
    return m.group(1) or m.group(2)


def list_artifacts(prefix: str = "", limit: int = 200) -> list[ResearchArtifact]:
    settings = get_settings()
    s3 = s3_client()
    resp = s3.list_objects_v2(Bucket=settings.s3_research_bucket, Prefix=prefix, MaxKeys=limit)
    out: list[ResearchArtifact] = []
    for obj in resp.get("Contents", []):
        key = obj["Key"]
        url = s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": settings.s3_research_bucket, "Key": key},
            ExpiresIn=900,
        )
        out.append(
            ResearchArtifact(
                key=key,
                sleeve=_sleeve_from_key(key),
                size_bytes=int(obj.get("Size", 0)),
                last_modified=obj["LastModified"],
                presigned_url=url,
            )
        )
    out.sort(key=lambda a: a.last_modified, reverse=True)
    return out


def presign(key: str) -> str:
    settings = get_settings()
    return s3_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.s3_research_bucket, "Key": key},
        ExpiresIn=900,
    )


def fetch_object_metadata(key: str) -> dict[str, Any]:
    settings = get_settings()
    return s3_client().head_object(Bucket=settings.s3_research_bucket, Key=key)
