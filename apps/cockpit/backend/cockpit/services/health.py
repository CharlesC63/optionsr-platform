"""Health service — heartbeats + CloudWatch alarms (cached)."""

import time
from datetime import datetime, timezone
from typing import Any

from cachetools import TTLCache

from cockpit.aws import cloudwatch_client, dynamodb_resource
from cockpit.config import get_settings
from cockpit.models import AgentHeartbeat
from cockpit.models.schemas import CloudWatchAlarmState

AGENT_NAMES = [
    "orchestrator",
    "monitor",
    "risk",
    "execution",
    "signal_research",
    "regime",
    "hypothesis",
]

_alarm_cache: TTLCache[str, list[CloudWatchAlarmState]] = TTLCache(maxsize=1, ttl=60)
_modal_cache: TTLCache[str, int] = TTLCache(maxsize=1, ttl=60)
_disconnects_cache: TTLCache[str, int] = TTLCache(maxsize=1, ttl=60)


def heartbeats() -> list[AgentHeartbeat]:
    table = dynamodb_resource().Table(get_settings().dynamodb_heartbeats_table)
    items = table.scan().get("Items", [])
    by_agent = {str(i["agent"]): i for i in items}
    now = datetime.now(timezone.utc)
    out: list[AgentHeartbeat] = []
    for name in AGENT_NAMES:
        item = by_agent.get(name)
        if item is None:
            out.append(
                AgentHeartbeat(agent=name, last_seen=now, healthy=False, error_count_1h=0)
            )
            continue
        ls_raw = item.get("last_seen")
        last_seen = datetime.fromisoformat(ls_raw) if isinstance(ls_raw, str) else now
        healthy = (now - last_seen).total_seconds() < 120
        out.append(
            AgentHeartbeat(
                agent=name,
                last_seen=last_seen,
                healthy=healthy,
                error_count_1h=int(item.get("error_count_1h", 0)),
            )
        )
    return out


def _cache_or(cache: TTLCache[str, Any], key: str, fn: Any) -> Any:
    if key in cache:
        return cache[key]
    val = fn()
    cache[key] = val
    return val


def alarms() -> list[CloudWatchAlarmState]:
    def _fetch() -> list[CloudWatchAlarmState]:
        cw = cloudwatch_client()
        try:
            resp = cw.describe_alarms(AlarmNamePrefix="optionsr-", MaxRecords=50)
        except Exception:  # noqa: BLE001
            return []
        out: list[CloudWatchAlarmState] = []
        for a in resp.get("MetricAlarms", []):
            out.append(
                CloudWatchAlarmState(
                    name=a["AlarmName"],
                    state=a.get("StateValue", "INSUFFICIENT_DATA"),
                    reason=a.get("StateReason"),
                    updated_at=a.get("StateUpdatedTimestamp", datetime.now(timezone.utc)),
                )
            )
        return out

    return _cache_or(_alarm_cache, "all", _fetch)


def modal_queue_depth() -> int:
    def _fetch() -> int:
        cw = cloudwatch_client()
        try:
            resp = cw.get_metric_statistics(
                Namespace="OptionsR/Modal",
                MetricName="QueueDepth",
                StartTime=datetime.now(timezone.utc).replace(microsecond=0),
                EndTime=datetime.now(timezone.utc),
                Period=60,
                Statistics=["Maximum"],
            )
        except Exception:  # noqa: BLE001
            return 0
        points = resp.get("Datapoints", [])
        return int(points[-1]["Maximum"]) if points else 0

    return _cache_or(_modal_cache, "depth", _fetch)


def broker_disconnects_24h() -> int:
    def _fetch() -> int:
        cw = cloudwatch_client()
        try:
            resp = cw.get_metric_statistics(
                Namespace="OptionsR/Broker",
                MetricName="Disconnects",
                StartTime=datetime.fromtimestamp(time.time() - 86400, tz=timezone.utc),
                EndTime=datetime.now(timezone.utc),
                Period=3600,
                Statistics=["Sum"],
            )
        except Exception:  # noqa: BLE001
            return 0
        return int(sum(p["Sum"] for p in resp.get("Datapoints", [])))

    return _cache_or(_disconnects_cache, "d", _fetch)


def reset_caches() -> None:
    _alarm_cache.clear()
    _modal_cache.clear()
    _disconnects_cache.clear()
