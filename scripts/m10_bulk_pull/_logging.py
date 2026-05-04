"""Structured JSON logging for the M10 pull.

Each log record is one JSON object per line so the logs can be tailed into
CloudWatch / Loki later without reparsing. Secrets are NEVER logged: the
``redact`` helper exists so callers can build dict payloads that exclude
known-secret keys before they hit the formatter.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

_REDACTED_KEYS = frozenset(
    {
        "password",
        "username",
        "secret",
        "api_key",
        "token",
        "authorization",
        "MASSIVE_API_KEY",
    }
)


def redact(d: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of ``d`` with secret-shaped keys masked."""
    out: dict[str, Any] = {}
    for k, v in d.items():
        out[k] = "***" if k.lower() in {x.lower() for x in _REDACTED_KEYS} else v
    return out


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        # Allow callers to pass extra={"ctx": {...}} for structured fields.
        ctx = getattr(record, "ctx", None)
        if isinstance(ctx, dict):
            payload["ctx"] = redact(ctx)
        return json.dumps(payload, default=str)


_configured = False


def configure(level: int = logging.INFO) -> None:
    """Idempotently install the JSON formatter on the root logger."""
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    configure()
    return logging.getLogger(name)


__all__ = ["configure", "get_logger", "redact"]
