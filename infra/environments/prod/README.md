# Prod environment

Phase 0 sketch only. Full wiring lands when v1 ships to live trading.

Copy `../dev/` and harden:

- Multi-AZ RDS, encrypted backups with longer retention
- Redis cluster mode with replicas
- ALB HTTPS only, ACM cert for the cockpit hostname
- WAF rules in front of ALB
- Bucket and lock table named `optionsr-tfstate-prod` and `optionsr-tflock-prod`
- `deletion_protection = true` on RDS
- Tighter IAM scopes
