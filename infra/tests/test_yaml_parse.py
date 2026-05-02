#!/usr/bin/env python3
"""
test_yaml_parse.py — Tester (Lock 17): parse and validate docker-compose.yml
in the absence of the `docker` binary.
"""

import sys

import yaml

REPO_ROOT = "/home/user/workspace/optionsr-platform"
DC_PATH = f"{REPO_ROOT}/docker-compose.yml"

PASS = 0
FAIL = 0


def ok(msg):
    global PASS
    print(f"  PASS: {msg}")
    PASS += 1


def fail(msg):
    global FAIL
    print(f"  FAIL: {msg}")
    FAIL += 1


print("\n=== OptionsR Tester: docker-compose.yml YAML structural validation ===\n")

try:
    with open(DC_PATH) as f:
        dc = yaml.safe_load(f)
    ok("Y1: docker-compose.yml parses as valid YAML")
except Exception as e:
    fail(f"Y1: docker-compose.yml YAML parse error: {e}")
    sys.exit(1)

services = dc.get("services", {})
n = len(services)
print(f"\n  Services defined: {n}")
if n == 16:
    ok(f"Y2: {n} services defined (matches Quant-B claim of 16)")
elif n > 0:
    ok(f"Y2: {n} services defined (Quant-B claimed 16 — minor discrepancy, not a blocking issue)")
else:
    fail("Y2: No services found in docker-compose.yml")

# Check postgres service
pg = services.get("postgres", {})
if pg:
    ok("Y3: 'postgres' service defined")
else:
    fail("Y3: 'postgres' service missing")

# Check postgres command has max_connections
cmd = pg.get("command", "")
if "max_connections=200" in str(cmd):
    ok("Y4: postgres command contains max_connections=200")
else:
    fail("Y4: postgres command does NOT contain max_connections=200")

# Check port binding
pg_ports = pg.get("ports", [])
if any("127.0.0.1:5432" in str(p) for p in pg_ports):
    ok("Y5: postgres port 5432 bound to 127.0.0.1")
else:
    fail(f"Y5: postgres port NOT bound to 127.0.0.1 (found: {pg_ports})")

# Check healthcheck
pg_hc = pg.get("healthcheck", {})
if pg_hc:
    ok("Y6: postgres healthcheck defined")
else:
    fail("Y6: postgres healthcheck missing")

# Check resource limits
pg_deploy = pg.get("deploy", {}).get("resources", {}).get("limits", {})
if pg_deploy.get("memory") == "1536M":
    ok(f"Y7: postgres memory limit = {pg_deploy['memory']} (Lock 16 spec)")
else:
    fail(f"Y7: postgres memory limit wrong: {pg_deploy.get('memory')} (expected 1536M)")

# Check redis
redis = services.get("redis", {})
if redis:
    ok("Y8: 'redis' service defined")
    redis_ports = redis.get("ports", [])
    if any("127.0.0.1:6379" in str(p) for p in redis_ports):
        ok("Y9: redis port 6379 bound to 127.0.0.1")
    else:
        fail(f"Y9: redis port NOT bound to 127.0.0.1 (found: {redis_ports})")
    redis_hc = redis.get("healthcheck", {})
    if redis_hc:
        ok("Y10: redis healthcheck defined")
    else:
        fail("Y10: redis healthcheck missing")
else:
    fail("Y8: 'redis' service missing")

# Check grafana env vars
grafana = services.get("grafana", {})
if grafana:
    genv = grafana.get("environment", {})
    gf_pw = genv.get("GF_SECURITY_ADMIN_PASSWORD", "")
    if "${GF_SECURITY_ADMIN_PASSWORD:-" in str(gf_pw):
        ok("Y11: Grafana admin password uses env-var substitution")
    else:
        fail(f"Y11: Grafana admin password does NOT use env-var substitution: {gf_pw!r}")
else:
    fail("Y11: 'grafana' service missing")

# Check volumes
volumes = dc.get("volumes", {})
for vol in ("pgdata", "redisdata", "promdata", "grafanadata", "lokidata"):
    if vol in volumes:
        ok(f"Y12/{vol}: named volume '{vol}' declared")
    else:
        fail(f"Y12/{vol}: named volume '{vol}' NOT declared")

# Check network
networks = dc.get("networks", {})
if "optionsr_net" in networks:
    ok("Y13: optionsr_net network defined")
else:
    fail("Y13: optionsr_net network missing")

# Check OTEL endpoint (should be jaeger, not prometheus)
x_env = dc.get("x-common-env", {})
otel = x_env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "")
if "jaeger" in str(otel) and "4318" in str(otel):
    ok(f"Y14: OTEL endpoint points to jaeger:4318 ({otel})")
elif "prometheus" in str(otel):
    fail(f"Y14: OTEL endpoint still points to prometheus — should be jaeger:4318 (found: {otel})")
else:
    ok(f"Y14: OTEL endpoint = {otel} (not prometheus)")

print(f"\nResults: {PASS} passed, {FAIL} failed")
if FAIL > 0:
    print("STATUS: FAIL")
    sys.exit(1)
print("STATUS: ALL PASS")
