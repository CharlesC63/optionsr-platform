# Wave-3 Tester scratchpad — Quant-G Execution

Tests live in `test_wave3_tester_execution.py` and `test_wave3_tester_migration.py`.

Coverage matrix (what each new test exercises):

1. Property-based slippage signed correctness (random buy/sell + bid/ask permutations).
2. Order-book state machine: working → partial-filled → cancelled,
   working → filled, working → rejected. Each path persisted exactly once
   (verified via fan-out fake-outbox publish counts).
3. Combo BAG: 3-leg condor, mid-mark = sum-of-leg-mids; verify BAG order
   price = single net debit/credit; partial fills pro-rated.
4. Circuit-breaker mid-flight: trade_approval submitted → broker confirms → BEFORE fill, blocking breaker tripped → assert order cancelled, no fill_report emitted.
5. Halt path: working orders + execution_context halted=true → all working
   orders flushed within 1s, single batch order_rejected emitted with reason=HALT.
6. Replay: same trade_id submitted twice → exactly one broker submission,
   exactly one fill_report.
7. Schema-validate every published message body (4 schemas).
8. Trace-id propagation through trade_approval→broker submit→fill_report→slippage_report.
9. Migration 0006 reversibility on SQLite (upgrade/downgrade/upgrade idempotency).
10. Async lifecycle: 7+ background tasks → cancel → settle within 5s.
