# Module: secrets

Provisions AWS Secrets Manager secret shells for Phase 3 production. Real
values are NEVER committed and NEVER pushed by terraform. Apply this module,
then seed values manually.

## Provisioned shells

| Logical key          | Path                              | Owner          |
|----------------------|-----------------------------------|----------------|
| `ibkr_username`      | `optionsr/prod/ibkr/username`     | execution-agent |
| `ibkr_password`      | `optionsr/prod/ibkr/password`     | execution-agent |
| `thetadata_token`    | `optionsr/prod/thetadata/token`   | hypothesis, research |
| `modal_token_id`     | `optionsr/prod/modal/token_id`    | hypothesis     |
| `modal_token_secret` | `optionsr/prod/modal/token_secret`| hypothesis     |

## Manual seeding (post-apply)

```sh
# Paper account credentials only — Phase 4 live swap is a separate ticket.
aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/ibkr/username \
  --secret-string "$IBKR_PAPER_USERNAME"

aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/ibkr/password \
  --secret-string "$IBKR_PAPER_PASSWORD"

aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/thetadata/token \
  --secret-string "$THETADATA_TOKEN"

aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/modal/token_id \
  --secret-string "$MODAL_TOKEN_ID"

aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/modal/token_secret \
  --secret-string "$MODAL_TOKEN_SECRET"
```

The `lifecycle.ignore_changes = [secret_string]` block on
`aws_secretsmanager_secret_version.placeholder` ensures terraform does not
overwrite seeded values on subsequent applies.

## Phase 4 boundary

When Charles signs the Phase 4 capital ramp, a SEPARATE module will create
`optionsr/prod/ibkr/live/*` shells. The paper shells in this module will
remain untouched — execution agent reads `IBKR_PAPER` env var at task start
to choose which secret path to load.
