# VAIDH — Production Deployment Guide

> **Notice:** Providing Dockerfiles, Compose, Nginx, and CI configuration files does **not** mean a live production environment is deployed or HTTPS is active. Complete every verification check below before onboarding real users or legal documents.

---

## 1. Supported Topology (Current Architecture)

```text
Internet (HTTPS :443, HTTP :80 -> 301)
   └── Nginx reverse proxy (deploy/nginx/vaidh.conf)
         ├── /                  -> frontend:3000 (Next.js production server)
         ├── /api/              -> backend:8000  (FastAPI / Uvicorn, 1 worker)
         ├── /api/v1/ws/        -> backend:8000  (WebSocket upgrade)
         └── internal network   -> postgres:5432 (PostgreSQL 17, no host port)
                                   encrypted blobs in PostgreSQL `document_blobs`
                                   (optional legacy volume: vaidh_encrypted_storage)
```

### Mandatory Single-Worker Constraint
Run **exactly 1 backend worker and 1 backend replica** (`--workers 1`, `replicas: 1`) while:
- `SlidingWindowRateLimiter` (Phase 7E.3) stores state in process memory.
- `RealtimeHub` stores WebSocket room subscriptions in process memory.

Scaling beyond 1 backend worker/replica requires a shared rate-limiting backend and an external `RealtimeBroker` (e.g., Redis or PostgreSQL `LISTEN`/`NOTIFY`), which are not implemented in this repository.

---

## 2. Environment Variables & Secrets

Copy [.env.production.example](file:///Users/apple/Desktop/VAIDH/.env.production.example) to a protected location **outside** source control (`chmod 0600`). Never commit real secrets.

- **PostgreSQL:** `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `VAIDH_DATABASE_URL` (`postgresql+psycopg://...`). SQLite is rejected when `VAIDH_ENV=production`.
- **Encrypted storage backend:** `VAIDH_STORAGE_BACKEND=database` is required in production (encrypted document blobs are stored in PostgreSQL `document_blobs` as `BYTEA`; ephemeral filesystem storage is rejected). `docker-compose.prod.yml` sets `VAIDH_STORAGE_BACKEND: database` explicitly; the `vaidh_encrypted_storage` volume is retained only for optional legacy/migration use.
- **HTTPS & Cookies:** `VAIDH_FRONTEND_ORIGIN` (`https://...`, no wildcards), `VAIDH_SESSION_COOKIE_SECURE=true`, `VAIDH_SESSION_COOKIE_NAME`, `VAIDH_SESSION_TTL_HOURS > 0`.
- **Demo accounts:** Do **not** set `VAIDH_DEMO_PASSWORD` in production. Demo seeding, database reset, and demo-account logins are rejected when `VAIDH_ENV=production`.
- **Encryption key ring (Phase 7E.2):**
  - `VAIDH_STORAGE_KEY_ID` (non-default identifier for new writes).
  - `VAIDH_STORAGE_KEY_B64` (base64-encoded 32-byte AES-256-GCM key; local key-file fallback is disabled).
  - `VAIDH_STORAGE_PREVIOUS_KEYS_JSON` (optional JSON object mapping historical `key_id` → base64 32-byte key; must not duplicate `VAIDH_STORAGE_KEY_ID`).
  - **Key retention limit:** Automated fleet-wide resumable re-encryption and key retirement are **not** implemented. Keep every historical key in `VAIDH_STORAGE_PREVIOUS_KEYS_JSON` until every database row and blob referencing that `key_id` has been re-encrypted and verified.
- **Secret provisioning limit:** No cloud KMS provider integration is implemented. Use your platform's secret injection mechanism to populate environment variables or mounted secret files at runtime, and back up keys separately from database and blob backups.

---

## 3. Database Migration Procedure (Run Once)

Do **not** let multiple application containers race to run migrations. Run Alembic **exactly once** per release after PostgreSQL is healthy and before starting the updated backend:

```bash
docker compose -f docker-compose.prod.yml --env-file /secure/path/vaidh.prod.env up -d postgres
docker compose -f docker-compose.prod.yml --env-file /secure/path/vaidh.prod.env run --rm --no-deps backend \
  alembic upgrade head
```

If a migration fails, inspect logs and fix before starting `backend`; do **not** run destructive downgrade/reset commands against production data.

---

## 4. Build & Startup

```bash
# Build images and start reference stack
docker compose -f docker-compose.prod.yml --env-file /secure/path/vaidh.prod.env build
docker compose -f docker-compose.prod.yml --env-file /secure/path/vaidh.prod.env up -d
```

- **Health checks:**
  - Backend liveness: `GET /api/v1/health/live` (confirms the process can serve HTTP without checking external dependencies).
  - Backend readiness: `GET /api/v1/health/ready` (verifies database connectivity, `document_blobs` storage access in `database` mode, and encryption key loading).
  - Backend legacy health: `GET /api/v1/health` (verifies database connectivity only).
  - Frontend: `GET /login`.
  - PostgreSQL: `pg_isready`.
- **Trusted reverse proxy:** `docker-compose.prod.yml` assigns `vaidh_internal` subnet `172.28.0.0/24` and pins `nginx` to static IP `172.28.0.10`. Uvicorn trusts forwarded headers (`X-Forwarded-For`, `X-Forwarded-Proto`) **only** from `FORWARDED_ALLOW_IPS=172.28.0.10` (defaulting to `127.0.0.1` outside Compose; never `*`). Backend port `8000` is never published on the host.
- **Graceful shutdown:** Uvicorn runs with `--timeout-graceful-shutdown 30`.

---

## 5. TLS Certificates & Renewal

`deploy/nginx/vaidh.conf` expects:
- `/etc/nginx/certs/fullchain.pem`
- `/etc/nginx/certs/privkey.pem`

Provision certificates via your CA / ACME client (e.g., Certbot) into `VAIDH_TLS_CERT_DIR`, configure automatic renewal, and reload Nginx after renewal (`docker compose -f docker-compose.prod.yml exec nginx nginx -s reload`).

---

## 6. Backup, Restore & Rollback

See [SECURITY_AND_ENGINEERING.md](file:///Users/apple/Desktop/VAIDH/docs/SECURITY_AND_ENGINEERING.md) for the coordinated recovery requirements:
1. **Database mode (production default):** `python -m app.services.backup` runs `pg_dump`, which includes both relational data and encrypted `document_blobs` ciphertext. Store the off-host separated key ring inventory alongside (but separate from) the PostgreSQL dump. (A separate `vaidh_encrypted_storage` archive is only produced in legacy `filesystem` mode.)
2. **Restore order:** key ring → PostgreSQL dump (including `document_blobs`; verify Alembic head) → verify DB-to-blob existence, decryption, and SHA-256 checksums (e.g., `verify_restored_documents`). Only restore a `vaidh_encrypted_storage` archive (`0600`) when migrating from legacy `filesystem` mode.
3. **Rollback:** Redeploy the previous container image tag. Only roll back schema changes if the previous migration is confirmed reversible and compatible with live data.

---

## 7. Known Operational Limitations & Unresolved Advisories

- **Single-process backend:** In-memory rate limiting and `RealtimeHub`.
- **Outbound email:** Password-reset foundation exists (`password_reset_tokens`), but no SMTP/email provider is configured.
- **No external KMS:** Keys are supplied via runtime env/secret injection.
- **No full observability stack:** Structured JSON logging, request IDs, `/api/v1/metrics`, and `/api/v1/health/ready` exist, but external log/metric aggregation and alerting infrastructure are not provisioned in this repository.
- **Frontend dependency audit:** Latest local `npm audit` (with `next@15.5.31` and `postcss@8.5.35` override) reported 0 vulnerabilities across 113 dependencies. Re-run `npm audit` regularly in CI and before releases, as new advisories can be published at any time.

---

## 8. Render Free + Vercel Hobby Checklist

See [render.yaml](file:///Users/apple/Desktop/VAIDH/render.yaml) for the free-tier single-service backend Blueprint (no paid database resource is provisioned).

### Render Backend (`https://vaidh.onrender.com`)
- `VAIDH_ENV=production`
- `VAIDH_STORAGE_BACKEND=database` (required; Render Free local disk is ephemeral)
- `VAIDH_DATABASE_URL`: PostgreSQL URL with TLS (`sslmode=require` where supported by the provider; `postgres://` and `postgresql://` are normalized automatically to `postgresql+psycopg://`)
- `VAIDH_STORAGE_KEY_ID`: non-default active key identifier
- `VAIDH_STORAGE_KEY_B64`: base64-encoded 32-byte AES-256-GCM key (never commit)
- `VAIDH_STORAGE_PREVIOUS_KEYS_JSON`: optional historical key map for key rotation
- `VAIDH_FRONTEND_ORIGIN=https://vaidh-kappa.vercel.app` (exact HTTPS origin, no trailing slash)
- `VAIDH_SESSION_COOKIE_SECURE=true`
- `VAIDH_SESSION_COOKIE_SAMESITE=none` (required for cross-site Vercel ↔ Render cookies and WebSockets)
- `VAIDH_DEMO_MODE_ENABLED=false` (do not set `VAIDH_DEMO_PASSWORD` when disabled)
- **Single worker:** Keep `--workers 1` and `numInstances: 1` (in-process `RealtimeHub` and rate limiter).
- **Proxy headers:** `FORWARDED_ALLOW_IPS` retains the secure loopback-only default (`127.0.0.1`) in `backend/Dockerfile` (Compose pins Nginx to `172.28.0.10`). Do not set `*` or guess Render proxy IP ranges. Until Render's exact trusted proxy configuration is verified from live platform documentation/traffic, client IP-based rate limiting may see the proxy address instead of individual end-user IPs.
- **Health check:** `/api/v1/health/ready` (liveness: `/api/v1/health/live`). `backend/Dockerfile` binds dynamically to Render's runtime `${PORT:-8000}`.

### Vercel Frontend (`https://vaidh-kappa.vercel.app`)
- Set `NEXT_PUBLIC_API_BASE_URL=https://vaidh.onrender.com` at **build time** (production `next build` fails loudly if missing or blank).
- **Rebuild** after changing `NEXT_PUBLIC_API_BASE_URL` (values are inlined during build).

### Operational Limitations (Free Tier)
- **Cold starts & sleep:** Render Free instances sleep when idle and take ~30–60s to wake; WebSockets reconnect via bounded exponential backoff.
- **Ephemeral filesystem:** All uploaded and edited content must use `VAIDH_STORAGE_BACKEND=database`.
- **Single-instance WebSockets & rate limiting:** State lives in process memory; horizontal scaling requires an external broker/store.
- **PostgreSQL retention & backups:** Free-tier PostgreSQL plans may have expiration windows and tight storage/connection limits; run regular `pg_dump` backups (which include `document_blobs` in database mode) and verify restores against a real PostgreSQL instance.
- **No external email provider:** Password reset and invitation tokens are not emailed automatically.
- **Backend dependency scan:** Run `pip-audit` in CI (`.github/workflows/ci.yml`); it is not installed in the local dev venv.
