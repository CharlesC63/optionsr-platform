#!/usr/bin/env bash
# Bring up the full OptionsR stack locally via docker-compose.
#
# Starts all seven agents, three services, Postgres, Redis, Prometheus,
# Grafana, and Loki. Tails logs until the user hits Ctrl-C, at which point
# the stack remains running in the background. Use scripts/stop_local.sh
# (or `docker compose down`) to tear it down.
#
# Endpoints once up:
#   - Orchestrator        http://localhost:8001/health
#   - Regime              http://localhost:8002/health
#   - Hypothesis          http://localhost:8003/health
#   - Signal research     http://localhost:8004/health
#   - Risk                http://localhost:8005/health
#   - Execution           http://localhost:8006/health
#   - Monitor             http://localhost:8007/health
#   - SpotGamma viz       http://localhost:9001/
#   - Scanner cockpit     http://localhost:9002/cockpit
#   - Research lab        http://localhost:9003/
#   - Prometheus          http://localhost:9090/
#   - Grafana             http://localhost:3000/  (admin / optionsr)
#   - Loki                http://localhost:3100/ready

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if ! command -v docker >/dev/null 2>&1; then
    echo "docker is required but not found on PATH"
    exit 1
fi

echo "Building images and starting stack..."
docker compose up --build -d

echo
echo "Stack is up. Tail logs with: docker compose logs -f"
echo "Tear down with:              docker compose down"
echo
docker compose ps
