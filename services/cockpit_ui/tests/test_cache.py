"""Unit tests for the dependency-free TTL+LRU cache."""

from __future__ import annotations

import time

import pytest
from optionsr_service_cockpit_ui.cache import TTLCache


def test_set_and_get_round_trip() -> None:
    cache = TTLCache(ttl=10.0)
    cache.set("k", {"value": 1})
    assert cache.get("k") == {"value": 1}
    assert "k" in cache
    assert len(cache) == 1


def test_get_missing_key_returns_none() -> None:
    cache = TTLCache(ttl=10.0)
    assert cache.get("absent") is None
    assert "absent" not in cache


def test_ttl_expiry_evicts_entry() -> None:
    cache = TTLCache(ttl=0.01)
    cache.set("k", 1)
    time.sleep(0.02)
    assert cache.get("k") is None
    assert len(cache) == 0


def test_lru_eviction_when_over_max() -> None:
    cache = TTLCache(ttl=10.0, max_entries=2)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.set("c", 3)
    # ``a`` should have been evicted as least-recently-used.
    assert cache.get("a") is None
    assert cache.get("b") == 2
    assert cache.get("c") == 3


def test_get_promotes_entry_to_mru() -> None:
    cache = TTLCache(ttl=10.0, max_entries=2)
    cache.set("a", 1)
    cache.set("b", 2)
    # Touch ``a`` so ``b`` becomes LRU.
    assert cache.get("a") == 1
    cache.set("c", 3)
    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.get("c") == 3


def test_overwrite_refreshes_position() -> None:
    cache = TTLCache(ttl=10.0, max_entries=2)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.set("a", 99)  # refresh
    cache.set("c", 3)
    assert cache.get("a") == 99
    assert cache.get("b") is None


def test_clear_empties_cache() -> None:
    cache = TTLCache(ttl=10.0)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.clear()
    assert len(cache) == 0


def test_invalid_ttl_raises() -> None:
    with pytest.raises(ValueError):
        TTLCache(ttl=-1)


def test_invalid_max_entries_raises() -> None:
    with pytest.raises(ValueError):
        TTLCache(ttl=1.0, max_entries=0)


def test_ttl_property_exposed() -> None:
    cache = TTLCache(ttl=2.5)
    assert cache.ttl == 2.5
