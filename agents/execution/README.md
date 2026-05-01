# Execution Agent

The Execution Agent (§2.6) turns approved trade tickets into broker orders,
tracks fills, reports slippage, and notifies Risk + Monitor + Orchestrator.

## Responsibilities

- Consume `trade_approval` (durable, exactly-once via `dedup_key=trade_id`).
- Convert each approval into a broker order (combo `BAG` for multi-leg).
- Track parent + children in the in-memory order book and persist to
  `execution_order_book`.
- On fill / partial fill: publish `fill_report`, `slippage_report`, and
  `position_delta` durably; persist `execution_fills` + `execution_slippage`.
- On reject: publish `order_rejected` durably; persist `execution_rejections`.
- React to `circuit_breaker_set` (any blocking breaker → cancel all working
  orders, refuse new submissions) and `execution_context_update` (stress/halt
  → flush working orders).
- Trace IDs propagate inbound → outbound.

## Broker layer

Production wires `ib_async` to IBKR. The default is a `MockBroker` that
implements the same `BrokerProtocol` surface used to talk to IBKR
(`qualifyContractsAsync`, `placeOrder`, `cancelOrder`, `reqExecutions`,
event callbacks). The mock supports deterministic test injection:

- queued fills (full / partial / sequenced)
- queued rejects with IBKR error codes (`201` insufficient margin, `200`
  contract not found, `162` historical data, `1100` connection lost, etc.)
- queued timeouts

## Run

```bash
uv run python -m execution
```

Or via uvicorn:

```bash
uv run uvicorn execution.__main__:app --host 0.0.0.0 --port 8006
```

## Persistence

Migration `0006_execution_state.py` (down_revision `0005`) creates:

- `execution_order_book` — outstanding/working orders, parents + children
  (UNIQUE on `trade_id`).
- `execution_fills` — per-fill log (UNIQUE on `order_id`).
- `execution_slippage` — per-fill slippage measurements.
- `execution_rejections` — broker rejections.

## Tests

```bash
uv run pytest agents/execution/tests -q --no-cov
```
