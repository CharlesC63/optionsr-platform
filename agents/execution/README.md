# execution-agent — container image

Multi-stage Python 3.12 + ib_async runtime. ARM64 only — must match ECS
Fargate `runtime_platform.cpu_architecture = "ARM64"`.

## Build

```sh
docker buildx build \
  --platform linux/arm64 \
  --tag 569016464204.dkr.ecr.us-east-1.amazonaws.com/optionsr/execution-agent:latest \
  --load \
  .
```

## Push (Phase 3 deploy step — NOT part of this terraform wave)

```sh
aws --profile optionsr ecr get-login-password --region us-east-1 \
  | docker login --username AWS --password-stdin 569016464204.dkr.ecr.us-east-1.amazonaws.com

docker buildx build \
  --platform linux/arm64 \
  --tag 569016464204.dkr.ecr.us-east-1.amazonaws.com/optionsr/execution-agent:latest \
  --push \
  .
```

## Runtime

The container expects:

| Env / secret             | Source                                | Notes                              |
|--------------------------|---------------------------------------|------------------------------------|
| `IBKR_HOST`              | task definition env                   | IB Gateway private IP              |
| `IBKR_PORT`              | task definition env                   | `4002` (paper)                     |
| `IBKR_TRADING_MODE`      | task definition env                   | `paper`                            |
| `IBKR_USERNAME`          | Secrets Manager `optionsr/prod/ibkr/username` | injected by ECS at task start |
| `IBKR_PASSWORD`          | Secrets Manager `optionsr/prod/ibkr/password` | injected by ECS at task start |
