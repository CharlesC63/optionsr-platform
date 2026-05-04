#!/usr/bin/env bash
# Idempotent cron installer for the nightly s3 sync.
#
# - Adds the entry only if it isn't already present.
# - Resolves SCRIPT to an absolute path so `cd` doesn't matter.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="${SCRIPT_DIR}/s3_sync.sh"
DATA_ROOT="${OPTIONSR_DATA_ROOT:-$HOME/optionsr-data}"
LOG="${DATA_ROOT}/_meta/cron.log"
ENTRY="0 3 * * * ${SCRIPT} >> ${LOG} 2>&1"

if ! [[ -x "${SCRIPT}" ]]; then
  chmod +x "${SCRIPT}"
fi
mkdir -p "${DATA_ROOT}/_meta"

CURRENT="$(crontab -l 2>/dev/null || true)"
if echo "${CURRENT}" | grep -Fq -- "${SCRIPT}"; then
  echo "cron entry already installed"
  exit 0
fi

# Append; preserve existing entries.
{ echo "${CURRENT}"; echo "${ENTRY}"; } | sed '/^$/d' | crontab -
echo "cron entry installed: ${ENTRY}"
