"""Parse a TOS Strategy Report CSV into a clean per-bar fixture CSV."""

from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path

SCHEMAS: dict[str, list[str]] = {
    "ten_x_bars": [
        "tag", "ts", "open", "high", "low", "close", "volume",
        "state", "plus_di", "minus_di", "adx",
    ],
    "quant_pivots": [
        "tag", "ts", "open", "high", "low", "close",
        "pivot", "r1", "s1", "r2", "s2", "at_r1", "at_s1",
    ],
    "momentum_continuation": [
        "tag", "ts", "open", "high", "low", "close",
        "ema_fast", "ema_slow", "macd", "signal", "hist",
        "long_dot", "short_dot",
    ],
    "reversal_signals": [
        "tag", "ts", "open", "high", "low", "close",
        "rsi", "bull_div", "bear_div", "bull_signal", "bear_signal",
    ],
    "ready_aim_fire": [
        "tag", "ts", "open", "high", "low", "close",
        "f3", "sc", "major_long", "major_short", "minor_long", "minor_short",
    ],
    "hi_lo_pro": [
        "tag", "ts", "open", "high", "low", "close",
        "full_k", "full_d", "long_signal", "short_signal",
    ],
    "squeeze_ultra": [
        "tag", "ts", "open", "high", "low", "close",
        "bb_upper", "bb_lower", "kc_upper", "kc_lower",
        "squeeze_type", "momentum",
    ],
}

PAYLOAD_RE = re.compile(r"((?:10x|QP|MC|RS|RAF|HLP|SQU)\|[^,;\"]+)")


def parse(indicator: str, raw_path: Path, out_path: Path) -> int:
    if indicator not in SCHEMAS:
        raise SystemExit(f"Unknown indicator '{indicator}'. Choices: {list(SCHEMAS)}")

    schema = SCHEMAS[indicator]
    rows: list[dict[str, str]] = []

    with raw_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = PAYLOAD_RE.search(line)
            if not m:
                continue
            parts = m.group(1).split("|")
            if len(parts) != len(schema):
                continue
            row = dict(zip(schema, parts, strict=True))
            rows.append(row)

    if not rows:
        raise SystemExit("No payload rows parsed.")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=schema[1:])
        writer.writeheader()
        for row in rows:
            row.pop("tag", None)
            writer.writerow(row)

    return len(rows)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--indicator", required=True, choices=list(SCHEMAS))
    p.add_argument("--input", required=True, type=Path)
    p.add_argument("--symbol", required=True)
    p.add_argument("--timeframe", required=True)
    p.add_argument(
        "--fixtures-dir",
        type=Path,
        default=Path("libs/optionsr_core/tests/test_fixtures"),
    )
    args = p.parse_args()

    out = args.fixtures_dir / f"{args.indicator}_{args.symbol}_{args.timeframe}.csv"
    n = parse(args.indicator, args.input, out)
    print(f"Wrote {n} rows -> {out}")


if __name__ == "__main__":
    main()
