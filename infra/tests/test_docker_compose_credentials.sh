#!/usr/bin/env bash
# test_docker_compose_credentials.sh
# Tester (Lock 17): regression tests for Audit Finding 3 credential hardcoding.
# Does NOT use set -e to avoid arithmetic evaluation issues.
#
# Usage: bash infra/tests/test_docker_compose_credentials.sh
# Exit 0 = all pass, 1 = failures

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DC="${REPO_ROOT}/docker-compose.yml"
GI="${REPO_ROOT}/.gitignore"

PASS=0
FAIL=0

pass() { echo "  PASS: $*"; PASS=$((PASS+1)); }
fail() { echo "  FAIL: $*"; FAIL=$((FAIL+1)); }

echo ""
echo "=== OptionsR Tester: docker-compose.yml credential regression tests ==="
echo ""

# T1: No bare POSTGRES_PASSWORD: optionsr
if grep -qE "^[[:space:]]+POSTGRES_PASSWORD:[[:space:]]+optionsr[[:space:]]*$" "${DC}"; then
  fail "T1: POSTGRES_PASSWORD is hardcoded bare 'optionsr'"
else
  pass "T1: POSTGRES_PASSWORD bare 'optionsr' not found"
fi

# T2: No bare GF_SECURITY_ADMIN_PASSWORD: optionsr
if grep -qE "^[[:space:]]+GF_SECURITY_ADMIN_PASSWORD:[[:space:]]+optionsr[[:space:]]*$" "${DC}"; then
  fail "T2: GF_SECURITY_ADMIN_PASSWORD is hardcoded bare 'optionsr'"
else
  pass "T2: GF_SECURITY_ADMIN_PASSWORD bare 'optionsr' not found"
fi

# T3: env-var substitution present for POSTGRES_PASSWORD
if grep -qE '\$\{POSTGRES_PASSWORD:-' "${DC}"; then
  pass "T3: POSTGRES_PASSWORD uses env-var substitution pattern"
else
  fail "T3: POSTGRES_PASSWORD substitution pattern missing"
fi

# T4: env-var substitution present for GF_SECURITY_ADMIN_PASSWORD
if grep -qE '\$\{GF_SECURITY_ADMIN_PASSWORD:-' "${DC}"; then
  pass "T4: GF_SECURITY_ADMIN_PASSWORD uses env-var substitution pattern"
else
  fail "T4: GF_SECURITY_ADMIN_PASSWORD substitution pattern missing"
fi

# T5: max_connections=200 in postgres command
if grep -qE 'max_connections=200' "${DC}"; then
  pass "T5: postgres command includes max_connections=200"
else
  fail "T5: max_connections=200 NOT found"
fi

# T6: Port 5432 bound to 127.0.0.1
if grep -qE '127\.0\.0\.1:5432:5432' "${DC}"; then
  pass "T6: Port 5432 bound to 127.0.0.1"
else
  fail "T6: Port 5432 NOT bound to 127.0.0.1"
fi

# T7: Port 6379 bound to 127.0.0.1
if grep -qE '127\.0\.0\.1:6379:6379' "${DC}"; then
  pass "T7: Port 6379 bound to 127.0.0.1"
else
  fail "T7: Port 6379 NOT bound to 127.0.0.1"
fi

# T8: docker-compose.override.yml in .gitignore
if grep -qE 'docker-compose\.override\.yml' "${GI}"; then
  pass "T8: docker-compose.override.yml is in .gitignore"
else
  fail "T8: docker-compose.override.yml NOT in .gitignore"
fi

# T9: *.tfvars in .gitignore
if grep -qE '\*\.tfvars' "${GI}"; then
  pass "T9: *.tfvars in .gitignore"
else
  fail "T9: *.tfvars NOT in .gitignore"
fi

# T10: redisdata named volume declared
if grep -qE '^\s+redisdata:' "${DC}"; then
  pass "T10: redisdata named volume defined"
else
  fail "T10: redisdata named volume missing"
fi

# T11: POSTGRES_DSN uses env-var substitution (common-env block)
if grep -qE 'POSTGRES_DSN.*\$\{POSTGRES_PASSWORD:-' "${DC}"; then
  pass "T11: POSTGRES_DSN in common-env uses env-var substitution"
else
  fail "T11: POSTGRES_DSN does not use env-var substitution"
fi

# T12: No .env file in .gitignore exclusion (should be ignored)
if grep -qE '^\.env$' "${GI}"; then
  pass "T12: .env is in .gitignore"
else
  fail "T12: .env NOT in .gitignore"
fi

echo ""
echo "Results: ${PASS} passed, ${FAIL} failed"
if [ "${FAIL}" -gt 0 ]; then
  echo "STATUS: FAIL"
  exit 1
fi
echo "STATUS: ALL PASS"
exit 0
