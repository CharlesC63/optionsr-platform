# `cockpit_service` Terraform module

Deploys the OptionsR Cockpit operator UI as a Fargate service behind the existing shared ALB, fronted by Cognito Hosted UI.

## What it creates

- ECS task definition (ARM64, 0.5 vCPU / 1 GB) and service (1 desired)
- ALB target group + listener rule (host-header match)
- CloudWatch log group `/optionsr/cockpit`
- Cognito user pool (single-user, MFA mandatory) + user pool client + Hosted UI domain
- IAM execution role + task role (read-only DynamoDB / S3 / CloudWatch)

## What it does NOT create

- The ALB itself, the ACM cert, the VPC, or the ECS cluster — those come from Phase 3 substrate
- The Cognito user — Charles creates that manually in the console after apply
- Initial DynamoDB rows — populated by execution-agent (Phase 3)

## Cost (idle, us-east-1)

| Component | Monthly |
|---|---|
| Fargate (0.5 vCPU, 1 GB, 24/7) | ~$11 |
| CloudWatch Logs (low volume) | ~$1 |
| Cognito (single user, free tier) | $0 |
| ALB target group / rule | $0 (rides existing ALB) |
| **Total** | **~$12 / mo** |

## Inputs

See `variables.tf`. Required: `vpc_id`, `private_subnet_ids`, `alb_listener_arn`, `host_header`, `ecs_cluster_arn`, `ecs_security_group_ids`, `container_image`, `dynamodb_table_arns`, `research_bucket_arn`.

## Post-apply checklist

1. Push the cockpit container image to ECR at `var.container_image`.
2. In the AWS console, create the Cognito user (Charles's email). MFA enrolment happens on first sign-in.
3. Add a Route 53 A-record for `var.host_header` aliased to the shared ALB.
4. Verify `https://<host_header>/healthz` returns `ok`.
