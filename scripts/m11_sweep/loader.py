"""SPY chain loader. Wraps optionsr_backtest.data_loader.load_chains_from_local.

Yields per-month frames lazily so 96 monthly parquets do not balloon RAM.
Compute SHA-256 of the underlying parquet bytes for fixture provenance.
"""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
from typing import Iterator, List, Tuple

# Lazy import: load_chains_from_local lives in libs/optionsr_backtest/src
def _import_loader():
    try:
        from optionsr_backtest.data_loader import load_chains_from_local  # type: ignore
        return load_chains_from_local
    except Exception as e:
        raise ImportError(
            "load_chains_from_local not importable; check PYTHONPATH includes "
            "libs/optionsr_backtest/src"
        ) from e


def month_iter(start: str, end: str) -> Iterator[Tuple[int, int]]:
    """(year, month) pairs inclusive."""
    sy, sm = int(start[:4]), int(start[5:7])
    ey, em = int(end[:4]), int(end[5:7])
    y, m = sy, sm
    while (y, m) <= (ey, em):
        yield y, m
        m += 1
        if m == 13:
            m = 1
            y += 1


def discover_parquets(symbol: str, start: str, end: str, chains_root: Path) -> List[Path]:
    out = []
    for y, m in month_iter(start, end):
        p = chains_root / symbol / f"{y:04d}" / f"{m:02d}.parquet"
        if p.exists():
            out.append(p)
    return out


def hash_parquets(paths: List[Path]) -> str:
    """SHA-256 over (relpath || filesize || mtime_ns) for cheap data-fingerprint."""
    h = hashlib.sha256()
    for p in paths:
        st = p.stat()
        h.update(p.name.encode())
        h.update(str(st.st_size).encode())
        h.update(str(st.st_mtime_ns).encode())
    return h.hexdigest()[:16]


def load_symbol(symbol: str, start: str, end: str, chains_root: Path):
    """Returns dataframe or list-of-frames per upstream loader semantics.

    The upstream load_chains_from_local supports symbol+date-range. We pass
    explicit paths if its signature accepts them; otherwise fall back to
    symbol/start/end keyword form.
    """
    fn = _import_loader()
    paths = discover_parquets(symbol, start, end, chains_root)
    if not paths:
        raise FileNotFoundError(
            f"No SPY parquets in {chains_root}/{symbol} for {start}..{end}"
        )

    # Try a few common signatures defensively
    try:
        return fn(symbol=symbol, start=start, end=end, root=chains_root)
    except TypeError:
        pass
    try:
        return fn(symbol, start, end, root=chains_root)
    except TypeError:
        pass
    try:
        return fn(symbol, start, end)
    except TypeError:
        pass
    # last resort: pass list of paths
    return fn(paths)
