#!/usr/bin/env bash
# OptionsR developer bootstrap.
#
# Sets up a clean local development environment from a fresh repo checkout:
#   1. Verifies Python 3.12 is available (uv will install if missing)
#   2. Creates a uv virtualenv at .venv/
#   3. Installs every workspace lib in editable mode
#   4. Installs every agent and service package in editable mode
#   5. Installs pre-commit hooks
#   6. Runs ruff and pytest to confirm the environment is healthy
#
# Run this once after cloning the repo. Re-run after pulling changes that
# touch pyproject.toml or add a new lib/agent/service.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

echo "[1/6] Checking uv installation"
if ! command -v uv >/dev/null 2>&1; then
    echo "uv not found. Installing via pip..."
    python3 -m pip install --user "uv>=0.4.18"
fi
uv --version

echo "[2/6] Creating virtualenv with Python 3.12"
uv venv --python 3.12 .venv

echo "[3/6] Installing workspace libs in editable mode"
for lib in libs/optionsr_core libs/optionsr_data libs/optionsr_bt \
           libs/optionsr_ml libs/optionsr_safety libs/optionsr_viz; do
    if [ -d "$lib" ]; then
        echo "  installing $lib"
        uv pip install -e "$lib"
    fi
done

echo "[4/6] Installing agents and services in editable mode"
for pkg in agents/* services/*; do
    if [ -f "$pkg/pyproject.toml" ]; then
        echo "  installing $pkg"
        uv pip install -e "$pkg"
    fi
done

echo "[5/6] Installing pre-commit hooks"
uv pip install pre-commit
.venv/bin/pre-commit install

echo "[6/6] Running smoke checks (ruff + pytest)"
.venv/bin/ruff check .
.venv/bin/pytest -q

echo
echo "Bootstrap complete. Activate with: source .venv/bin/activate"
echo "Bring up the full stack with:  scripts/run_local.sh"
