# optionsr-db

Database layer for the OptionsR multi-agent autonomous options fund.

## What this package provides

- **Async engine factory** — `get_engine(url)` and `get_async_session_factory(url)` for asyncpg-backed SQLAlchemy 2.0 sessions.
- **Alembic migrations** — versioned schema management for all OptionsR Postgres tables.
- **Connection helper** — `connection.py` with pool config matching the 7-agent deployment target.

## Table inventory

### MVP tables (migration `0001_initial`) — needed before Wave 2 deploy

| Table | Purpose |
|---|---|
| `agent_outbox` | Transactional outbox for all inter-agent messages |
| `agent_dead_letter` | Failed/invalid messages for investigation + PagerDuty |
| `regime_history` | Daily + intraday regime classifications (append-only) |
| `signal_library` | Versioned signal definitions and validation state |
| `trade_ledger` | Every trade attempt with full lifecycle |
| `no_trade_ledger` | Every Risk Agent rejection (no-trade record) |
| `circuit_breaker_state` | Master kill-switch state per scope |

### Future tables (migration `0002+`)

| Table | Purpose |
|---|---|
| `hypothesis_registry` | Hypothesis documents + 8-gate validation state |
| `experiment_ledger` | Experiments run by Signal Research |
| `trade_journal` | Human-readable commentary on filled trades |

## Connection string

Stored in AWS Secrets Manager key `optionsr/postgres/url`:

```
postgresql+asyncpg://optionsr:<pw>@127.0.0.1:5432/optionsr
```

For Alembic (sync driver):
```
postgresql+psycopg2://optionsr:<pw>@127.0.0.1:5432/optionsr
```

## Running migrations

```bash
# From libs/optionsr_db/
alembic upgrade head

# Generate a new migration
alembic revision --autogenerate -m "add_hypothesis_registry"
```

## Schema authority

This package is owned by **Quant-C**. Schema changes require:
1. A design doc update in `optionsr_logs/research/agent_message_contracts.md`.
2. Lead Quant ratification + new lock.
3. A new numbered migration file.
4. 30-day N-1 schema overlap window for message types.

See `agent_message_contracts.md §6` for full versioning policy.

## Development

```bash
# Install with dev extras
uv pip install -e "libs/optionsr_db[dev]"

# Run tests (migration syntax check on SQLite)
pytest libs/optionsr_db --no-cov -q
```
