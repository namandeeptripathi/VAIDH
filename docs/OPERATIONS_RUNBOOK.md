# VAIDH — Operations, Monitoring & Incident Runbook

> **Honesty notice:** This document defines alerting thresholds, RPO/RTO targets, backup verification steps, and runbooks matching the implemented backend endpoints. No external Prometheus/Alertmanager, PagerDuty/Slack delivery, or automated scheduled backup runner is currently configured in this repository.

---

## 1. Observability Endpoints

| Endpoint | Purpose | Access |
| --- | --- | --- |
| `GET /api/v1/health` | Backwards-compatible DB connectivity check. | Internal / Docker |
| `GET /api/v1/health/live` | Liveness probe (process alive; does not touch DB or storage). | Internal / orchestrator |
| `GET /api/v1/health/ready` | Readiness probe checking DB (`SELECT 1`), storage dir read/write access, and encryption key availability without scanning blobs or leaking paths/secrets. Returns `503` if any dependency fails. | Internal / Docker `HEALTHCHECK` |
| `GET /api/v1/metrics` | Prometheus text-format metrics with bounded low-cardinality labels (`method`, route template, `status_class`). | **Internal-only:** requires `VAIDH_METRICS_TOKEN` bearer token if set, else loopback IP (`127.0.0.1`/`::1`) only. Blocked (`403`) at Nginx. |

### Key Metric Names
- `vaidh_http_requests_total{method,route,status_class}` — total requests.
- `vaidh_http_request_duration_ms_sum{method,route}` / `vaidh_http_request_duration_ms_count{method,route}` — request latency.
- `vaidh_http_active_requests` — in-flight HTTP requests.
- `vaidh_auth_failures_total` — failed auth attempts (`401` on `/api/v1/auth/*`).
- `vaidh_rate_limit_hits_total` — HTTP `429` rejections.
- `vaidh_storage_failures_total` — encrypted storage failures.
- `vaidh_db_ready` — `1` if DB ready, `0` if unavailable.
- `vaidh_ws_active_connections` — active in-process WebSocket connections.

### Structured Logging & Request Correlation
- When `VAIDH_ENV=production`, `vaidh.*` loggers emit JSON lines containing `timestamp`, `severity`, `service`, `env`, `logger`, `message`, `request_id`, `method`, `route`, `status_code`, and `duration_ms`.
- `X-Request-ID` is validated (`^[A-Za-z0-9._-]{1,64}$`), replaced with a UUIDv4 if malformed/oversized, echoed on all responses, and forwarded by Nginx.
- Sensitive dictionary keys (`password`, `token`, `authorization`, `cookie`, `key_b64`, `ciphertext`, `plaintext`, `content`) are recursively redacted.

---

## 2. Alerting Specification (Proposed Targets)

| Alert | Severity | Trigger Condition | Recommended Response |
| --- | --- | --- | --- |
| Elevated HTTP 5xx rate | Critical | 5xx > 2% of requests over 5m | Inspect JSON logs by `request_id`, check `/health/ready`, review recent deploys. |
| Sustained high latency | Warning | p95 > 2s for 10m | Check PostgreSQL pool/connections, slow queries, and storage I/O. |
| Database connectivity failure | Critical | `vaidh_db_ready == 0` for 1m | Verify PostgreSQL container/service health, network, and credentials. |
| Encrypted storage failure | Critical | `vaidh_storage_failures_total` increases or `/health/ready` reports `storage: unavailable` | Check volume mount, free disk space, and `0700`/`0600` ownership (`vaidh` UID 10001). |
| Auth abuse / rate-limit spike | Warning | `vaidh_rate_limit_hits_total` > 20 in 5m or `vaidh_auth_failures_total` > 50 in 5m | Inspect edge Nginx logs for source IPs; consider temporary edge blocks. |
| Backup missed or failed | Critical | Backup age > 25h (daily) or failed verification job | Re-run backup, verify off-host copy, escalate if unresolved within 4h. |
| Disk capacity high | Warning / Critical | > 80% warning, > 90% critical on DB or blob volume | Expand volume or archive verified old snapshots safely; never delete live blobs. |
| Container unhealthy / restart loop | Critical | Docker healthcheck failing or restarts > 3 in 10m | Inspect container logs for `ProductionConfigurationError` or dependency errors. |

---

## 3. Backup & Recovery Monitoring (Phase 7E.6)

Implemented module: [backup.py](file:///Users/apple/Desktop/VAIDH/backend/app/services/backup.py) (validated with disposable PostgreSQL 17.11 end-to-end backup & restore drill).

- **Logical backups vs PITR:** `backup_postgres()` creates **logical** custom-format `pg_dump` backups verified via `pg_restore --list`. Continuous WAL archiving / Point-in-Time Recovery (PITR) is **not** configured in this repository; configure managed PostgreSQL PITR on your production host if sub-daily RPO is required.
- **Encrypted blobs:** `backup_encrypted_blobs()` archives `VAIDH_STORAGE_ROOT` as `.tar.gz`, excludes `.tmp_*`/`.rot_*` temp files, never decrypts blobs, verifies readability/paths, and records SHA-256 checksums.
- **Separated key inventory:** `export_key_inventory()` exports active + historical `key_id` mappings (mode `0600`) and refuses any destination equal to or nested inside the DB or blob backup directories.
- **Overlap protection & retention:** `backup_lock()` enforces exclusive non-blocking `fcntl.flock`; `prune_backups()` retains the newest `keep_count` verified backup sets and matching `.meta.json`.
- **Monitoring hooks:** `check_backup_freshness()` detects missing/stale backups; `send_backup_alert()` provides a webhook boundary (returns `(False, "alert_webhook_not_configured")` when unset — never claims delivery without a real provider).
- **Proposed RPO/RTO targets:** RPO `≤ 1h` (requires external WAL/PITR) or `≤ 24h` (daily `pg_dump`); RTO `≤ 4h`. *Targets only — no scheduled cron/external backup target is active in this repo yet.*
- **Restore drill checklist (disposable infrastructure only):**
  1. Provision active + historical key ring in a disposable environment.
  2. Restore PostgreSQL dump (`restore_postgres_dump()`) into a disposable DB (`*test*` or `*restore*` name enforced) and confirm `alembic current` matches head.
  3. Restore encrypted blob archive (`restore_blob_archive()`, path-traversal guarded, mode `0600`).
  4. Run `verify_restored_documents()` to confirm every `documents.storage_key` exists, decrypts under its stored `encryption_key_id`, and matches `sha256_checksum`.

---

## 4. Incident Runbooks (Summary)

- **Startup fails with `ProductionConfigurationError`:** Check logs for the missing/invalid variable name (secrets are never echoed); fix env file and restart.
- **Readiness returns `503`:** Inspect `.checks` (`database`, `storage`, `encryption_key`) to isolate whether PostgreSQL, volume permissions, or `VAIDH_STORAGE_KEY_B64` failed.
- **Migration failure:** Do not run destructive resets or `downgrade` blindly; inspect failing migration revision, restore pre-migration snapshot on disposable host if needed, fix forward.
- **Rollback:** Redeploy previous container image tag (`backend`/`frontend`) and verify `/health/ready`.
- **Log tracing:** Filter JSON logs by `request_id` returned in the client's `X-Request-ID` header.

---

## 5. Preserved Outstanding Production-Readiness Blockers

These items remain **open** from Phases 7A–7E.4:
1. Frontend `postcss` (high, transitive via `next@15.5.31`) and `next` (moderate, direct) advisories — requires planned major upgrade to `next@16.x`.
2. Backend `pip-audit` not yet run locally (configured as an advisory step in `.github/workflows/ci.yml`).
3. No outbound email delivery provider wired for password reset tokens.
4. No external cloud KMS provider integration (runtime env/mounted-secret injection only).
5. No resumable fleet-wide batch re-encryption & key-retirement orchestrator script.
6. Single-process in-memory `SlidingWindowRateLimiter` and `RealtimeHub` (must stay 1 backend worker / 1 replica).
7. Broad PostgreSQL application-level workflow test coverage (beyond Phase 7E.1 integration tests).
8. Frontend does not yet display a warning banner when `SearchResponse.truncated === true` (Phase 7D).
9. Live Docker/Nginx/TLS deployment and automated backup/alert delivery have not been executed against a production host.
