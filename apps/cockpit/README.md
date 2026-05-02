# OptionsR Cockpit

Operator-facing web UI for monitoring the live agent fleet. Read-only in this wave; Phase 4 will enable operator write actions (kill-switch, position-flatten, sleeve pause) behind a feature flag.

## Layout

```
apps/cockpit/
├── backend/        FastAPI service — reads DynamoDB, S3, CloudWatch
├── frontend/       Vite + React + TypeScript
├── Dockerfile      Multi-stage: frontend → static → nginx + uvicorn
├── nginx.conf      Static + /api proxy + security headers
├── docker-compose.dev.yml   LocalStack for offline dev
└── Makefile        Convenience targets
```

## Local development

You need:

- Python 3.12, Node 20+
- Docker (for LocalStack)

First-time setup:

```bash
cd apps/cockpit
python -m venv backend/.venv && backend/.venv/bin/pip install -e "backend[dev]"
(cd frontend && npm install)
make cockpit-up      # start LocalStack
make seed            # populate fake DynamoDB + S3
make cockpit-dev     # backend on :8000, frontend on :5173 with proxy
```

Auth is disabled when `COCKPIT_AUTH_DISABLED=true` (the dev target sets this).

## Tests

```bash
make backend-test    # pytest, ≥90% coverage required
make frontend-test   # vitest
make e2e-test        # Playwright (downloads chromium on first run)
make typecheck       # ruff/mypy + tsc --noEmit
```

## Container

```bash
make docker-build       # builds optionsr/cockpit:dev
docker run --rm -p 8080:8080 \
  -e COCKPIT_AUTH_DISABLED=true \
  -e COCKPIT_AWS_ENDPOINT_URL=http://host.docker.internal:4566 \
  -e AWS_ACCESS_KEY_ID=test -e AWS_SECRET_ACCESS_KEY=test \
  optionsr/cockpit:dev
```

## Configuration (env vars)

All prefixed `COCKPIT_`:

| Var | Default | Notes |
|---|---|---|
| `AWS_REGION` | `us-east-1` | |
| `AWS_ENDPOINT_URL` | unset | Set for LocalStack |
| `DYNAMODB_POSITIONS_TABLE` | `optionsr-positions` | |
| `DYNAMODB_ORDERS_TABLE` | `optionsr-orders` | |
| `DYNAMODB_HYPOTHESIS_RUNS_TABLE` | `optionsr-hypothesis-runs` | |
| `DYNAMODB_SLEEVES_TABLE` | `optionsr-sleeves` | |
| `DYNAMODB_HEARTBEATS_TABLE` | `optionsr-agent-heartbeats` | |
| `S3_RESEARCH_BUCKET` | `optionsr-research-artifacts` | |
| `COGNITO_USER_POOL_ID` | unset | Required in prod |
| `COGNITO_APP_CLIENT_ID` | unset | Required in prod |
| `COGNITO_REGION` | `us-east-1` | |
| `FEATURE_FLAG_WRITES` | `false` | Hard-off this wave |
| `AUTH_DISABLED` | `false` | Dev only |

## Production deploy ordering

1. Build the image, push to ECR (`<account>.dkr.ecr.<region>.amazonaws.com/optionsr/cockpit:<tag>`).
2. `cd infra/environments/prod && terraform init && terraform plan -var=cockpit_image_tag=<tag>` — review the plan.
3. `terraform apply` (operator action, not in this PR).
4. In the AWS console, create the Cognito user (Charles's email + temporary password). MFA enrolment happens on first sign-in.
5. Add a Route 53 alias for `cockpit.optionsr.<domain>` pointing at the shared ALB.
6. Browse to `https://cockpit.optionsr.<domain>/healthz` to confirm 200 OK.

## Phase 4 boundary

Operator write actions exist as stubs in `cockpit/routers/admin.py`. They return HTTP 503 while `COCKPIT_FEATURE_FLAG_WRITES` is `false`. Phase 4 wires them to the execution-agent kill-switch and flips the flag.
