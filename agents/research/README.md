# research / scanner-agent — container image

ARM64 multi-stage build. Reads research artifacts from S3 and feeds the
hypothesis pipeline.

## Build

```sh
docker buildx build \
  --platform linux/arm64 \
  --tag 569016464204.dkr.ecr.us-east-1.amazonaws.com/optionsr/scanner-agent:latest \
  --load \
  .
```

## Push (deploy step — not part of the terraform wave)

```sh
aws --profile optionsr ecr get-login-password --region us-east-1 \
  | docker login --username AWS --password-stdin 569016464204.dkr.ecr.us-east-1.amazonaws.com

docker buildx build \
  --platform linux/arm64 \
  --tag 569016464204.dkr.ecr.us-east-1.amazonaws.com/optionsr/scanner-agent:latest \
  --push \
  .
```
