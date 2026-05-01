# Staging environment

Phase 0 sketch only. Full wiring lands when staging is needed for the
post-v1 strategy onboarding flow (4-week paper-Sharpe gate).

To populate, copy `../dev/main.tf`, `../dev/variables.tf`, `../dev/outputs.tf`,
`../dev/versions.tf`, and `../dev/backend.tf`, then update the bucket and
DynamoDB table names in `backend.tf` to `optionsr-tfstate-staging` and
`optionsr-tflock-staging`.
