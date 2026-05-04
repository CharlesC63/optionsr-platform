"""Tiny dependency-free TTL+LRU cache for upstream panel responses.

The Cockpit hits the visualization service on every render. The viz
service is fast, but a senior-quant operator console will keep many
tabs open and live-poll the same panels. A 5s TTL is plenty to absorb
the burst without going stale.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Hashable
from typing import Any


class TTLCache:
    """Thread-safe LRU cache with a uniform TTL.

    Entries expire ``ttl`` seconds after insertion. Reads on expired
    entries return ``None`` and evict the entry. The cache caps total
    size at ``max_entries`` using LRU eviction; this is deliberately
    coarse — the Cockpit's working set is tiny (≤30 unique panels).
    """

    def __init__(self, ttl: float = 5.0, max_entries: int = 256) -> None:
        if ttl < 0:
            raise ValueError("ttl must be non-negative")
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self._ttl = float(ttl)
        self._max = int(max_entries)
        self._store: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def ttl(self) -> float:
        return self._ttl

    def get(self, key: Hashable) -> Any | None:
        """Return the cached value or ``None`` if missing/expired."""
        now = time.monotonic()
        with self._lock:
            item = self._store.get(key)
            if item is None:
                return None
            expires_at, value = item
            if expires_at <= now:
                # Expired — drop and report a miss.
                del self._store[key]
                return None
            self._store.move_to_end(key)
            return value

    def set(self, key: Hashable, value: Any) -> None:
        """Insert or refresh ``key`` with the supplied value."""
        expires_at = time.monotonic() + self._ttl
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = (expires_at, value)
            while len(self._store) > self._max:
                self._store.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)

    def __contains__(self, key: Hashable) -> bool:
        return self.get(key) is not None
