# `hypothesis_batch`

Phase 6 — Hypothesis Agent runtime.

AWS Batch on Spot Fargate, ARM64. EventBridge cron `0 6 * * ? *` UTC = 02:00 ET. The container is the image built from `agents/hypothesis/Dockerfile` (entrypoint `python -m hypothesis.nightly`).

## Resources

| Kind | Name |
|---|---|
| `aws_batch_compute_environment` | `${name_prefix}-ce` |
| `aws_batch_job_queue` | `${name_prefix}-queue` |
| `aws_batch_job_definition` | `${name_prefix}-jobdef` |
| `aws_cloudwatch_log_group` | `/optionsr/${env}/hypothesis-nightly` |
| `aws_cloudwatch_event_rule` | `${name_prefix}-nightly` |
| `aws_cloudwatch_event_target` | (target on the rule above) |
| `aws_iam_role` × 3 | task, execution, events |
| `aws_iam_role_policy` × 2 | task inline, events inline |
| `aws_iam_role_policy_attachment` × 1 | execution ECS managed |
| `aws_dynamodb_table` × 1 (optional) | `optionsr-hypothesis-runs` |

Default plan delta when `create_runs_table = true`: **15 resources**.

## Tagging

Every resource is tagged with `Project=optionsr`, `Env=prod`, `ManagedBy=terraform`, `Phase=6`, `Subsystem=hypothesis`. Caller tags merge in.

## Manual override

Pause via DynamoDB:

```
aws dynamodb put-item --table-name optionsr-hypothesis-runs \
  --item '{"run_id":{"S":"PAUSE"},"created_at":{"S":"flag"},"paused":{"BOOL":true},"reason":{"S":"manual hold"}}'
```

The agent reads the flag at the very start of every run and exits early when set.
