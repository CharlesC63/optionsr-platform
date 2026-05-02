"""AWS client factories. Centralized so tests can swap endpoints."""

from functools import lru_cache
from typing import Any

import boto3

from cockpit.config import Settings, get_settings


def _kwargs(settings: Settings) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"region_name": settings.aws_region}
    if settings.aws_endpoint_url:
        kwargs["endpoint_url"] = settings.aws_endpoint_url
    return kwargs


@lru_cache(maxsize=1)
def dynamodb_resource() -> Any:
    return boto3.resource("dynamodb", **_kwargs(get_settings()))


@lru_cache(maxsize=1)
def s3_client() -> Any:
    return boto3.client("s3", **_kwargs(get_settings()))


@lru_cache(maxsize=1)
def cloudwatch_client() -> Any:
    return boto3.client("cloudwatch", **_kwargs(get_settings()))


def reset_clients() -> None:
    """For tests."""
    dynamodb_resource.cache_clear()
    s3_client.cache_clear()
    cloudwatch_client.cache_clear()
