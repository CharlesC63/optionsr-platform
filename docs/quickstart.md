# OptionsR Quickstart

Get a working development environment in under ten minutes.

## Prerequisites

- Python 3.12 (or let `uv` install it for you)
- Docker Desktop (for the full stack)
- Git
- Optional: AWS CLI v2 if you plan to run Terraform against the dev account

## Clone and bootstrap

```bash
git clone git@github.com:CharlesC63/optionsr-platform.git
cd optionsr-platform
git checkout feat/phase-0-scaffold   # until phase 0 lands on main

scripts/bootstrap_dev.sh
```

The bootstrap script:
- creates `.venv/` via `uv venv --python 3.12`
- installs every workspace lib in editable mode
- installs every agent and service package in editable mode
- installs pre-commit hooks
- runs `ruff check` and `pytest` to confirm the environment

If everything passes you should see:

```
59 passed, 1 skipped in X.XXs
```

The single skip is `test_ten_x_bars_parity_against_spy_csv`, which depends
on a TOS CSV fixture that Charles supplies separately.

## Run a single agent locally without Docker

```bash
source .venv/bin/activate
uvicorn optionsr_agent_orchestrator.main:app --port 8001 --reload
```

Then check:

```bash
curl http://localhost:8001/health
curl http://localhost:8001/version
```

## Bring up the full stack

```bash
scripts/run_local.sh
```

This builds every agent and service image and starts them along with
Postgres, Redis, Prometheus, Grafana, and Loki. Endpoints are listed in
the script header.

Tear down:

```bash
docker compose down
```

Add `-v` to wipe volumes (Postgres data, Grafana dashboards, etc.).

## Validate a sleeve YAML

```python
from configs.sleeves.schema import load_sleeve_yaml
sleeve = load_sleeve_yaml("configs/sleeves/sleeve_A.yaml")
print(sleeve.model_dump_json(indent=2))
```

## Trip the kill switch

The kill switch is callable two ways. Both write the same state file and
both take effect immediately for any agent that reads it before placing a
trade.

Python:

```python
from optionsr_safety import kill_switch
kill_switch.activate(reason="manual test from quickstart")
```

CLI:

```bash
optionsr-kill-switch activate --reason "manual test from quickstart"
optionsr-kill-switch status
optionsr-kill-switch deactivate --reason "test complete"
```

## Run the test suite

```bash
uv run pytest                                    # all tests
uv run pytest libs/optionsr_safety -q            # safety lib only
uv run pytest --cov=libs/optionsr_safety/src     # with coverage
```

CI requires 80% coverage globally and 100% on `libs/optionsr_safety`,
`agents/risk`, and `agents/execution`.

## Where to go next

- Read `docs/architecture.md` for the system topology.
- Read `docs/sleeve_yaml_spec.md` to write your first sleeve.
- Read `experiments/hypotheses/template.md` to file a new hypothesis.
- Read `CLAUDE.md` for the locked rules every contributor follows.
