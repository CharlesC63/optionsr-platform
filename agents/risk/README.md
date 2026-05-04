# risk-agent — container image

ARM64. Hot-path latency-sensitive. Reads positions/orders from DynamoDB.

## Build & push

```sh
docker buildx build --platform linux/arm64 \
  --tag 569016464204.dkr.ecr.us-east-1.amazonaws.com/optionsr/risk-agent:latest \
  --load .

# Push step (deploy wave only)
aws --profile optionsr ecr get-login-password --region us-east-1 \
  | docker login --username AWS --password-stdin 569016464204.dkr.ecr.us-east-1.amazonaws.com

docker buildx build --platform linux/arm64 \
  --tag 569016464204.dkr.ecr.us-east-1.amazonaws.com/optionsr/risk-agent:latest \
  --push .
```
