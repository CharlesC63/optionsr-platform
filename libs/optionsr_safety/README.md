# optionsr-safety

The non-negotiable safety lib. Enforces:

- **Kill switch** — single Python entry point AND CLI (``optionsr-kill-switch``)
- **Daily auto-halt** — disables all sleeves if daily P&L hits -2% ($120 on $6K)
- **Position hard cap** — $300 per name, regardless of Kelly
- **Shadow logger** — every recommendation also writes a "what would have
  happened" log alongside actual trades

CI requires **100% coverage** on this lib.

## Locked sizing caps

These are floors, never to be raised without a corresponding reversal entry
in ``MASTER_LOG.md``.

| Cap | Value | Source |
|-----|-------|--------|
| Per name | $300 | rule 7 of locked rules |
| Per sleeve | 25% of equity | rule 7 |
| Per day | 2% of equity | rule 7 |
| Per IV-vega point | 1% of bankroll | rule 7 |
| Daily auto-halt threshold | -2% P&L | rule 9 |

## Kill switch

Two entry points, both equivalent:

```bash
optionsr-kill-switch --reason "manual stop" --confirm
```

```python
from optionsr_safety import KillSwitch
await KillSwitch().trigger(reason="manual stop")
```

The kill switch:

1. Calls Risk Agent ``POST /sleeves/disable_all``
2. Calls Execution Agent ``POST /positions/flatten_all``
3. Writes a kill-event row to Postgres ``kill_events`` table
4. Emits an OpenTelemetry span tagged ``optionsr.kill_switch``
5. Returns only after both agents acknowledge

Re-enabling sleeves is manual.
