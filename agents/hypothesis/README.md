# hypothesis-agent — container image

ARM64. Houses sleeve scanners until Lock 19 lands. Bursty CPU; nightly cycle.

## Build & push

```sh
docker buildx build --platform linux/arm64 \
  --tag 569016464204.dkr.ecr.us-east-1.amazonaws.com/optionsr/hypothesis-agent:latest \
  --load .

aws --profile optionsr ecr get-login-password --region us-east-1 \
  | docker login --username AWS --password-stdin 569016464204.dkr.ecr.us-east-1.amazonaws.com

docker buildx build --platform linux/arm64 \
  --tag 569016464204.dkr.ecr.us-east-1.amazonaws.com/optionsr/hypothesis-agent:latest \
  --push .
```

## Runtime secrets

| Env                 | Source                                    |
|---------------------|-------------------------------------------|
| `THETADATA_TOKEN`   | `optionsr/prod/thetadata/token`           |
| `MODAL_TOKEN_ID`    | `optionsr/prod/modal/token_id`            |
| `MODAL_TOKEN_SECRET`| `optionsr/prod/modal/token_secret`        |
