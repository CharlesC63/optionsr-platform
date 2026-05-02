.PHONY: help cockpit-dev cockpit-up cockpit-down seed backend-test frontend-test e2e-test docker-build typecheck lint

help:
	@echo "Targets:"
	@echo "  cockpit-up      - start LocalStack"
	@echo "  cockpit-down    - stop LocalStack"
	@echo "  seed            - seed LocalStack DynamoDB + S3"
	@echo "  cockpit-dev     - run backend (8000) + frontend (5173) concurrently"
	@echo "  backend-test    - pytest with coverage"
	@echo "  frontend-test   - vitest"
	@echo "  e2e-test        - Playwright"
	@echo "  docker-build    - build the cockpit container image"

cockpit-up:
	docker compose -f docker-compose.dev.yml up -d
	@echo "waiting for LocalStack..."
	@for i in 1 2 3 4 5 6 7 8 9 10; do \
		curl -fs http://localhost:4566/_localstack/health > /dev/null && echo "ready" && exit 0; \
		sleep 2; \
	done; echo "timeout"; exit 1

cockpit-down:
	docker compose -f docker-compose.dev.yml down

seed:
	cd backend && \
	COCKPIT_AWS_ENDPOINT_URL=http://localhost:4566 \
	AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1 \
	.venv/bin/python -m cockpit.seeds.seed

cockpit-dev:
	@echo "starting backend on :8000 and frontend on :5173"
	@(cd backend && \
		COCKPIT_AWS_ENDPOINT_URL=http://localhost:4566 \
		COCKPIT_AUTH_DISABLED=true \
		AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1 \
		.venv/bin/uvicorn cockpit.main:app --reload --port 8000) & \
	(cd frontend && npm run dev); \
	wait

backend-test:
	cd backend && .venv/bin/pytest

frontend-test:
	cd frontend && npm run test

e2e-test:
	cd frontend && npx playwright install --with-deps chromium && npm run test:e2e

typecheck:
	cd frontend && npx tsc --noEmit
	cd backend && .venv/bin/mypy cockpit

lint:
	cd backend && .venv/bin/ruff check cockpit tests
	cd frontend && npm run lint

docker-build:
	docker build -t optionsr/cockpit:dev .
