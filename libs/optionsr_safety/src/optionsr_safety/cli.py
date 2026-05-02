"""CLI entry point: ``optionsr-kill-switch``.

Single Python entry point. Wires the production agent clients (Phase 1) and
runs :class:`KillSwitch.trigger`. Phase 0 ships a stub that prints the call
and returns 0 — the production wiring lands in Phase 1 with the agent
clients.
"""

from __future__ import annotations

import argparse
import sys


def kill_switch_main(argv: list[str] | None = None) -> int:
    """CLI entry. Returns 0 on success, non-zero on error."""
    parser = argparse.ArgumentParser(
        prog="optionsr-kill-switch",
        description="Trigger the OptionsR kill switch: flatten all positions, disable all sleeves.",
    )
    parser.add_argument("--reason", required=True, help="Reason logged to kill_events.")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Required confirmation flag. Prevents accidental invocation.",
    )
    args = parser.parse_args(argv)

    if not args.confirm:
        print(
            "kill switch NOT triggered: pass --confirm to actually execute.",
            file=sys.stderr,
        )
        return 2

    # Phase 0: print and return.
    # Phase 1: build the agent clients, instantiate KillSwitch, await trigger.
    print(
        f"kill switch invoked. reason={args.reason!r}. "
        f"phase-0 stub — production wiring lands in Phase 1."
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(kill_switch_main())
