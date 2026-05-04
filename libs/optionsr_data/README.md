# optionsr-data

Data adapters for the three locked sources:

- **Massive** — research-only historical options data
- **Unusual Whales (UW)** — research and live filter data (premium dominance, GEX, dark pool, etc.)
- **IBKR via `ib_async`** — live market data and order routing

## Locked rule

UW is a filter, never a trigger. The protocols in this lib enforce that
distinction at the type level: `OptionsScreenSource` (returns candidate
universes) is implemented by Massive and IBKR; `TradeFilterSource` is
implemented by UW. There is no protocol for "UW emits buy signal".

## Status

Phase 0: protocol definitions only. Concrete adapter implementations land in
Phase 1.
