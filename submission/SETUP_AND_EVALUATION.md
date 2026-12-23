# VAIDH — Setup & Evaluation Guide

This guide covers local development setup (SQLite), testing, Docker/production configuration (PostgreSQL), and troubleshooting based on the current repository implementation.

---

## 1. Prerequisites

| Tool | Required Version | Notes |
| --- | --- | --- |
| **Python** | `3.11+` | Declared in `backend/pyproject.toml`. CI and Docker image use Python `3.12`. |
| **`uv`** (or `python -m venv` + `pip`) | Latest | CI pins `uv 0.12.17` with `backend/uv.lock`. |
| **Node.js** | `20+` | CI and `frontend/Dockerfile` use Node `22`. Unit tests require `--experimental-strip-types` support. |
| **npm** | Bundled with Node.js | Installs dependencies from `frontend/package-lock.json`. |
| **Docker & Compose** *(optional)* | Recent | Only needed for the reference self-hosted production topology (`docker-compose.prod.yml`). |
| **PostgreSQL 17** *(optional)* | `17` | Required for production and for running PostgreSQL integration/backup tests locally. Not required for local SQLite dev. |

No Redis, Kafka, cloud storage, or external AI API keys are required for local evaluation.

---

## 2. Relevant Repository Structure

```text
VAIDH/
├── .env.example                 # Local development environment template
├── .env.production.example      # Production environment template (placeholders only)
├── docker-compose.prod.yml      # Reference production Compose stack (Postgres 17 + backend + frontend + Nginx)
├── render.yaml                  # Render Blueprint for single-worker backend
├── .github/workflows/ci.yml     # CI pipeline (SQLite, PostgreSQL 17, audits, frontend, Docker)
├── backend/
│   ├── alembic.ini
│   ├── alembic/versions/        # 0001_initial_schema -> 0010_document_blobs (head)
│   ├── app/                     # FastAPI application, seed, provision_demo, import_sources
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── Dockerfile
│   └── tests/                   # pytest suite (302 collected tests)
├── frontend/
│   ├── next.config.ts           # Same-origin /api/v1/:path* rewrite proxy
│   ├── package.json
│   ├── Dockerfile
│   ├── src/
│   ├── tests/                   # Node unit tests (91 test cases)
│   └── e2e/                     # Playwright E2E specs (11 test cases)
├── deploy/nginx/vaidh.conf      # Reference Nginx TLS reverse-proxy config
├── sample_data/                 # seed_data.json, source_manifest.json, 9 source files
└── scripts/reset_db.sh          # Local DB migrate + reset helper
```

---

## 3. Environment Configuration

### Local Development (`.env`)

Copy the template from the repository root (optional; `backend/app/config.py` provides local dev defaults):

```bash
cp .env.example .env
```

All variables in `.env.example` / `backend/app/config.py` relevant to local setup:

| Variable | Local Default / Template | Purpose |
| --- | --- | --- |
| `VAIDH_ENV` | `development` | Runtime mode (`development`, `test`, `production`). |
| `VAIDH_DATABASE_URL` | `sqlite:///./vaidh.db` | SQLAlchemy URL (resolved relative to `backend/` when running backend commands there). |
| `VAIDH_FRONTEND_ORIGIN` | `http://localhost:3000` | Allowed CORS origin, HTTP CSRF Origin check, and exact WebSocket `Origin` check. |
| `VAIDH_SESSION_COOKIE_NAME` | `vaidh_session` | `HttpOnly` opaque session cookie name. |
| `VAIDH_SESSION_TTL_HOURS` | `24` | Server-side session lifetime. |
| `VAIDH_SESSION_COOKIE_SECURE` | `false` | Must be `true` over HTTPS and in `production`. |
| `VAIDH_SESSION_COOKIE_SAMESITE` | `lax` | Cookie `SameSite` policy (`lax`, `strict`, `none`). |
| `VAIDH_DEMO_MODE_ENABLED` | `false` | Explicit opt-in flag for evaluation demo mode in non-dev environments. |
| `VAIDH_DEMO_PASSWORD` | `<local-demo-password>` | Local-only password hashed with Argon2id by `app.seed`. Do not reuse real passwords or commit real values. |
| `VAIDH_STORAGE_BACKEND` | `filesystem` | `filesystem` (local encrypted `.enc` files) or `database` (encrypted `document_blobs` BYTEA/BLOB; mandatory in production). |
| `VAIDH_STORAGE_ROOT` | `~/.vaidh/storage` | Directory for local encrypted blobs (outside repo). |
| `VAIDH_STORAGE_KEY_FILE` | `~/.vaidh/vaidh_storage.key` | Local 32-byte base64 key file (mode `0600`, outside repo; dev/test only). |
| `VAIDH_STORAGE_KEY_B64` | *(unset / optional)* | Base64-encoded 32-byte AES-256-GCM key; overrides `VAIDH_STORAGE_KEY_FILE`. |
| `VAIDH_STORAGE_KEY_ID` | `local-dev-key-1` | Active encryption key identifier stored with encrypted records/blobs. |
| `VAIDH_STORAGE_PREVIOUS_KEYS_JSON` | *(unset / optional)* | Optional JSON map of historical `key_id` → base64 32-byte key for decryption during key rotation. |
| `VAIDH_MAX_UPLOAD_BYTES` | `10485760` | Maximum upload size (10 MiB). |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8000` | Backend base URL used by `frontend/next.config.ts` proxy and build-time config. Required for production `next build`. |

Additional optional backend settings in `backend/app/config.py`: `VAIDH_LOG_LEVEL` (default `INFO`), `VAIDH_METRICS_TOKEN`, `VAIDH_INVITATION_TTL_HOURS` (`48`), `VAIDH_PASSWORD_RESET_TTL_MINUTES` (`30`), and per-endpoint rate-limit settings (e.g., `VAIDH_LOGIN_RATE_LIMIT_ATTEMPTS=5`, `VAIDH_LOGIN_RATE_LIMIT_WINDOW_SECONDS=300`, plus registration, workspace, client, matter, invitation, and password-reset thresholds).

> Never commit populated `.env` files, real passwords, tokens, or encryption keys.

---

## 4. Backend Setup & Storage Key Initialization (Local SQLite)

```bash
cd backend
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# Generate a local AES-256-GCM key outside the repository (~/.vaidh/vaidh_storage.key, mode 0600)
.venv/bin/python -m app.services.storage --generate-key
```

Alternatively, export `VAIDH_STORAGE_KEY_B64` with a base64-encoded 32-byte random key:

```bash
python3 -c "import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"
```

---

## 5. Database Migrations, Seeding & Sample Sources

Run all commands from `backend/`.

### Current Alembic Migration Chain

- `0001_initial_schema` → `0002_documents_and_folders` → `0003_encrypt_extracted_text` → `0004_editor_and_revisions` → `0005_branches_reviews_merges` → `0006_m4_corrective_integrity` → `0007_realtime_sync_seq` → `0008_ai_intelligence` → `0009_password_reset_tokens` → **`0010_document_blobs` (head)**

```bash
# Apply all migrations to head (0010_document_blobs)
.venv/bin/alembic upgrade head

# Verify single head
.venv/bin/alembic current
.venv/bin/alembic heads

# Seed firms, clients, matters, users, and memberships idempotently
.venv/bin/python -m app.seed

# Verify sample_data/source_manifest.json SHA-256 hashes (read-only)
.venv/bin/python -m app.import_sources

# Encrypt and import the 9 sample source files (8 initial + 1 staged replacement v2)
.venv/bin/python -m app.import_sources --import-db
```

### Safe Local Database Reset (Dev/Test Only)

```bash
# From backend/: clears tables in FK-safe order and re-seeds
.venv/bin/python -m app.seed --reset

# Re-import source document rows after reset
.venv/bin/python -m app.import_sources --import-db
```

Alternatively, `bash scripts/reset_db.sh` runs `alembic upgrade head` and `python -m app.seed --reset` (it does **not** re-run `import_sources --import-db`).

> `--reset` does **not** delete `sample_data/sources/` or encrypted blobs under `VAIDH_STORAGE_ROOT`. Database reset is permanently disabled when `VAIDH_ENV=production`.

### SQLite Foreign-Key Check

```bash
cd backend
.venv/bin/python -c "
import sqlite3
conn = sqlite3.connect('file:vaidh.db?mode=ro', uri=True)
print('PRAGMA foreign_key_check:', conn.execute('PRAGMA foreign_key_check').fetchall())
conn.close()
"
```

Expected: `PRAGMA foreign_key_check: []`.

---

## 6. Local Development Servers

### Terminal 1 — Backend API (`http://localhost:8000`)

```bash
cd backend
.venv/bin/uvicorn app.main:app --reload --port 8000
```

Health checks:
- `GET http://localhost:8000/api/v1/health` (DB connectivity)
- `GET http://localhost:8000/api/v1/health/live` (process liveness)
- `GET http://localhost:8000/api/v1/health/ready` (DB, storage backend, and encryption key)

### Terminal 2 — Frontend (`http://localhost:3000`)

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000`. The frontend proxies `/api/v1/:path*` to the backend via `frontend/next.config.ts`.

---

## 7. Seeded Demo Accounts (Local Only)

`python -m app.seed` creates these fictional accounts from `sample_data/seed_data.json` using `VAIDH_DEMO_PASSWORD` (see `.env.example` for the local development placeholder; do not reuse for real accounts):

| User ID | Name | Email | Firm | Matter Access & Role |
| --- | --- | --- | --- | --- |
| `A-PARTNER` | Maya Sen | `maya@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`partner`), `A-RESTRICTED-002` (`partner`) |
| `A-EDITOR-1` | Arjun Rao | `arjun@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`editor`), `A-RESTRICTED-002` (`editor`) |
| `A-EDITOR-2` | Nisha Verma | `nisha@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`editor`) |
| `A-REVIEWER` | Kabir Das | `kabir@reviewer.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`invited_reviewer`) |
| `B-MEMBER` | Leena Shah | `leena@iyermenon.example` | `Iyer & Menon Associates` (`FIRM-B`) | `B-MATTER-001` (`partner`) |

See [FEATURE_WALKTHROUGH.md](FEATURE_WALKTHROUGH.md) for guided evaluation workflows.

> **Production demo behavior:** When `VAIDH_ENV=production` and `VAIDH_DEMO_MODE_ENABLED=false` (the default), demo seeding, `--reset`, and demo-password logins are disabled, and setting `VAIDH_DEMO_PASSWORD` is rejected. An explicit evaluation demo mode exists only if `VAIDH_DEMO_MODE_ENABLED=true` is set alongside a strong non-default `VAIDH_DEMO_PASSWORD` (≥12 chars with letter and digit) and provisioned via `python -m app.provision_demo`.

---

## 8. Testing, Type Checking & Production Builds

### Backend Tests (SQLite + Unit/Security)

```bash
cd backend
.venv/bin/pytest -v
```

Current test inventory: `302` pytest tests collected across `backend/tests/` (verified via `pytest --collect-only -q`).

### PostgreSQL 17 Integration & Backup Recovery Tests

To run the PostgreSQL integration suite locally (matching `.github/workflows/ci.yml`), supply two disposable PostgreSQL 17 databases:

```bash
cd backend
VAIDH_TEST_POSTGRES_URL="postgresql+psycopg://<user>:<pass>@127.0.0.1:5432/<test_db>" \
VAIDH_TEST_POSTGRES_RESTORE_URL="postgresql+psycopg://<user>:<pass>@127.0.0.1:5432/<restore_db>" \
.venv/bin/pytest \
  tests/test_postgres_integration.py \
  tests/test_phase4_pass_a.py \
  tests/test_backup_recovery.py \
  -v -rs
```

`pg_dump`/`pg_restore` (PostgreSQL 17 client tools) are required for `test_backup_recovery.py`.

### Frontend Unit Tests, Typecheck & Build

> Stop `npm run dev` before running `npm run build` so they do not share `.next/` concurrently.

```bash
cd frontend
npm test         # Node test runner (91 test cases in frontend/tests/*.test.ts)
npm run typecheck
NEXT_PUBLIC_API_BASE_URL=https://vaidh.example.com npm run build
```

Production `next build` intentionally fails if `NEXT_PUBLIC_API_BASE_URL` (or `VAIDH_BACKEND_ORIGIN`) is missing or invalid.

### Playwright E2E Suite

Browser E2E specs (`11` test cases across `frontend/e2e/*.spec.ts`) are configured in `frontend/playwright.config.ts`:

```bash
cd frontend
npm run test:e2e
```

---

## 9. Docker-Based Reference Production Setup

`docker-compose.prod.yml` defines a single-host topology with **PostgreSQL 17**, **backend (1 worker/1 replica)**, **frontend**, and **Nginx** (TLS termination on `:443`, HTTP→HTTPS redirect on `:80`).

1. Copy `.env.production.example` to a protected path outside source control (`chmod 0600`) and replace every placeholder (`POSTGRES_PASSWORD`, `VAIDH_DATABASE_URL`, `VAIDH_FRONTEND_ORIGIN`, `VAIDH_STORAGE_KEY_B64`, `VAIDH_STORAGE_KEY_ID`, `NEXT_PUBLIC_API_BASE_URL`, `VAIDH_TLS_CERT_DIR`).
2. Start PostgreSQL and run migrations **once** before starting the backend:

```bash
docker compose -f docker-compose.prod.yml --env-file /secure/path/vaidh.prod.env up -d postgres
docker compose -f docker-compose.prod.yml --env-file /secure/path/vaidh.prod.env run --rm --no-deps backend \
  alembic upgrade head
```

3. Build and start the stack:

```bash
docker compose -f docker-compose.prod.yml --env-file /secure/path/vaidh.prod.env build
docker compose -f docker-compose.prod.yml --env-file /secure/path/vaidh.prod.env up -d
```

- **Mandatory single-worker constraint:** Keep `replicas: 1` and `--workers 1` while `RealtimeHub` and `SlidingWindowRateLimiter` remain in-process.
- **Trusted proxy:** Compose pins Nginx to `172.28.0.10` and sets `FORWARDED_ALLOW_IPS=172.28.0.10` (never `*`).
- **Storage backend:** `docker-compose.prod.yml` enforces `VAIDH_STORAGE_BACKEND=database` (encrypted `document_blobs` in PostgreSQL).

---

## 10. Production Deployment Architecture & Safeguards

### Live Hosting Configuration (Vercel + Render)

- **Frontend (`https://vaidh-kappa.vercel.app`):** Next.js hosted on Vercel with `NEXT_PUBLIC_API_BASE_URL=https://vaidh.onrender.com` set at build time.
- **Backend (`https://vaidh.onrender.com`):** Single-instance Docker web service defined in `render.yaml` (`numInstances: 1`, `healthCheckPath: /api/v1/health/ready`, `VAIDH_STORAGE_BACKEND=database`, `VAIDH_SESSION_COOKIE_SECURE=true`, `VAIDH_SESSION_COOKIE_SAMESITE=none`, `VAIDH_DEMO_MODE_ENABLED=false`).
- Note: `backend/Dockerfile` keeps `FORWARDED_ALLOW_IPS=127.0.0.1` by default; Render Free instances sleep when idle and have an ephemeral local filesystem.

### Startup Configuration Validation (`VAIDH_ENV=production`)

When `VAIDH_ENV=production`, `validate_production_settings()` runs in both `create_app()` and FastAPI lifespan startup and aborts with `ProductionConfigurationError` (without echoing secret values) unless:

| Variable | Production Requirement |
| --- | --- |
| `VAIDH_DATABASE_URL` | Non-empty, non-SQLite URL (e.g., `postgresql+psycopg://...`; `postgres://` and `postgresql://` are normalized automatically). |
| `VAIDH_FRONTEND_ORIGIN` | Explicit `https://` origin with no wildcards. |
| `VAIDH_SESSION_COOKIE_SECURE` | Must be `true`. |
| `VAIDH_SESSION_COOKIE_NAME` | Non-empty string. |
| `VAIDH_SESSION_TTL_HOURS` | Positive integer. |
| `VAIDH_STORAGE_BACKEND` | Must be `database` (`filesystem` is rejected). |
| `VAIDH_STORAGE_KEY_B64` | Required valid base64 32-byte key (local key-file fallback disabled). |
| `VAIDH_STORAGE_KEY_ID` | Must be non-empty and not `local-dev-key-1`. |
| `VAIDH_STORAGE_PREVIOUS_KEYS_JSON` | If set, must be a JSON object of unique `key_id` → valid 32-byte base64 keys (no duplicate of active `key_id`). |
| `VAIDH_DEMO_MODE_ENABLED` / `VAIDH_DEMO_PASSWORD` | With demo mode `false` (default), `VAIDH_DEMO_PASSWORD` must be unset/empty. With demo mode `true`, a strong non-default password is required. |

> Passing configuration validation does **not** certify production readiness. Operational monitoring, backup scheduling, key separation, multi-worker scaling, outbound email, and formal security testing remain separate requirements.

See [../docs/PRODUCTION_DEPLOYMENT.md](../docs/PRODUCTION_DEPLOYMENT.md) and [../docs/OPERATIONS_RUNBOOK.md](../docs/OPERATIONS_RUNBOOK.md) for full details.

---

## 11. Troubleshooting

| Symptom | Likely Cause | Fix |
| --- | --- | --- |
| `Storage encryption key not configured` | Key file missing and `VAIDH_STORAGE_KEY_B64` unset. | Run `.venv/bin/python -m app.services.storage --generate-key` from `backend/`. |
| `ProductionConfigurationError` on startup | One or more required production env vars are missing/unsafe. | Inspect the listed violation names (secrets are not printed) and update env config. |
| Login succeeds in `curl` but browser drops session cookie | Origin mismatch (`127.0.0.1` vs `localhost`) or `Secure=true` over HTTP. | Match browser URL to `VAIDH_FRONTEND_ORIGIN` and set `VAIDH_SESSION_COOKIE_SECURE=false` for local HTTP only. |
| WebSocket closes with `4401` | Missing/expired session or mismatched `Origin` header. | Sign in again and verify `VAIDH_FRONTEND_ORIGIN` matches the browser origin exactly. |
| Nested `backend/backend/vaidh.db` | Relative URL set to `sqlite:///./backend/vaidh.db` while running inside `backend/`. | Use `sqlite:///./vaidh.db`. |
| Next.js build fails with `NEXT_PUBLIC_API_BASE_URL must be configured` | Production `next build` run without backend origin env var. | Pass `NEXT_PUBLIC_API_BASE_URL=https://...` (or `VAIDH_BACKEND_ORIGIN`). |
| Corrupted `.next/` cache during build | `npm run build` executed while `npm run dev` was running. | Stop `npm run dev`, remove `frontend/.next`, and re-run `npm run build`. |
| `npm test` fails on `--experimental-strip-types` or dyld error | Node version too old or broken Homebrew native library link. | Install/use a working Node 22+ runtime. |
| Seeded documents missing after `--reset` | `seed.py --reset` clears DB rows only. | Run `.venv/bin/python -m app.import_sources --import-db` from `backend/`. |
