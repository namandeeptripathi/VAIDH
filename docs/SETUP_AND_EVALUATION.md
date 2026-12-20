# VAIDH — Setup & Evaluation Guide

This guide walks an evaluator through setting up, running, testing, and verifying VAIDH from a clean checkout on macOS/Linux.

---

## 1. Prerequisites

| Tool | Required Version | Notes |
| --- | --- | --- |
| **Python** | `3.11+` | Tested with Python `3.12` via `uv` (`backend/pyproject.toml`). |
| **`uv`** (or `python -m venv` + `pip`) | Latest | Used in project commands to create `backend/.venv`. |
| **Node.js** | `20+` | Frontend unit tests use `node --experimental-strip-types --test`. |
| **npm** | Bundled with Node.js | Installs `frontend/package.json` dependencies. |

No Docker, Redis, PostgreSQL, cloud storage, or external AI API keys are required.

---

## 2. Environment Configuration

From the repository root, copy the example file to create local overrides (optional; safe defaults exist in `backend/app/config.py`):

```bash
cp .env.example .env
```

All supported variables from `.env.example`:

| Variable | Default / Example Value | Purpose |
| --- | --- | --- |
| `VAIDH_ENV` | `development` | Runtime mode (`development`, `test`, `production`). Simulated AI delivery fields are blocked outside `development`/`test`. |
| `VAIDH_DATABASE_URL` | `sqlite:///./vaidh.db` | SQLAlchemy DB URL (relative to `backend/` when running backend commands from `backend/`). |
| `VAIDH_FRONTEND_ORIGIN` | `http://localhost:3000` | Allowed CORS origin and exact WebSocket `Origin` check (CSWSH protection). |
| `VAIDH_SESSION_COOKIE_NAME` | `vaidh_session` | `HttpOnly` opaque session cookie name. |
| `VAIDH_SESSION_TTL_HOURS` | `24` | Server-side session lifetime. |
| `VAIDH_SESSION_COOKIE_SECURE` | `false` | Set `true` when serving over HTTPS. |
| `VAIDH_SESSION_COOKIE_SAMESITE` | `lax` | Cookie `SameSite` attribute (`lax`, `strict`, `none`). |
| `VAIDH_DEMO_PASSWORD` | `vaidh-local-demo-pass` | Local-only password hashed with Argon2id when seeding `sample_data/seed_data.json`. |
| `VAIDH_STORAGE_ROOT` | `~/.vaidh/storage` | Private directory for AES-256-GCM encrypted file blobs (outside the repo). |
| `VAIDH_STORAGE_KEY_FILE` | `~/.vaidh/vaidh_storage.key` | Local 32-byte base64 AES-256-GCM key file (mode `0600`, outside the repo). |
| `VAIDH_STORAGE_KEY_B64` | *(unset / optional)* | Base64-encoded 32-byte key that overrides `VAIDH_STORAGE_KEY_FILE` if set. |
| `VAIDH_STORAGE_KEY_ID` | `local-dev-key-1` | Key identifier recorded in encryption metadata. |
| `VAIDH_MAX_UPLOAD_BYTES` | `10485760` | Maximum upload size (10 MiB). |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8000` | Backend base URL used by the Next.js frontend and WebSocket URL builder. |

> Never commit `.env`, real passwords, or key files to version control.

---

## 3. Backend Setup & Storage Key Initialization

```bash
cd backend
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# Generate the local AES-256-GCM encryption key outside the repository (~/.vaidh/vaidh_storage.key, mode 0600)
.venv/bin/python -m app.services.storage --generate-key
```

If you prefer setting the key via environment variable instead of a key file, export `VAIDH_STORAGE_KEY_B64` (base64 encoding of exactly 32 random bytes).

---

## 4. Database Migration, Seeding & Sample Source Import

Run all commands below from `backend/`:

```bash
# Apply all Alembic migrations (0001_initial_schema -> 0008_ai_intelligence)
.venv/bin/alembic upgrade head

# Seed firms, clients, matters, users, and memberships idempotently
.venv/bin/python -m app.seed

# Read-only verification of sample_data/source_manifest.json SHA-256 hashes
.venv/bin/python -m app.import_sources

# Encrypt and import the 8 initial source files + 1 staged replacement (v2)
.venv/bin/python -m app.import_sources --import-db
```

### Resetting the Database Safely

```bash
# From backend/: clears M1-M6 tables in FK-safe order (keeps PRAGMA foreign_keys = ON) and re-seeds
.venv/bin/python -m app.seed --reset

# Re-import source document rows if you want the 9 sample documents restored after --reset
.venv/bin/python -m app.import_sources --import-db
```

Alternatively, `bash scripts/reset_db.sh` runs `alembic upgrade head` and `python -m app.seed --reset`.

> **Important:** `--reset` only clears SQLite database tables across Milestones 1–6. It does **not** delete `sample_data/sources/` or encrypted blobs under `VAIDH_STORAGE_ROOT`.

---

## 5. Frontend Setup

```bash
cd frontend
npm install
```

---

## 6. Starting Backend and Frontend

### Terminal 1 — Backend API (`http://localhost:8000`)

```bash
cd backend
.venv/bin/uvicorn app.main:app --reload --port 8000
```

Verify health:

```bash
curl http://localhost:8000/api/v1/health
```

### Terminal 2 — Frontend (`http://localhost:3000`)

```bash
cd frontend
npm run dev
```

Open `http://localhost:3000` in your browser.

---

## 7. Demo Accounts

All seeded accounts share the local dev password configured in `VAIDH_DEMO_PASSWORD` (default in `.env.example`: `vaidh-local-demo-pass`):

| User ID | Name | Email | Firm | Matter Access & Role |
| --- | --- | --- | --- | --- |
| `A-PARTNER` | Maya Sen | `maya@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`partner`), `A-RESTRICTED-002` (`partner`) |
| `A-EDITOR-1` | Arjun Rao | `arjun@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`editor`), `A-RESTRICTED-002` (`editor`) |
| `A-EDITOR-2` | Nisha Verma | `nisha@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`editor`) |
| `A-REVIEWER` | Kabir Das | `kabir@reviewer.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`invited_reviewer`) |
| `B-MEMBER` | Leena Shah | `leena@iyermenon.example` | `Iyer & Menon Associates` (`FIRM-B`) | `B-MATTER-001` (`partner`) |

See [FEATURE_WALKTHROUGH.md](FEATURE_WALKTHROUGH.md) for guided scenarios using these accounts.

---

## 8. Running Tests, Typecheck & Production Build

### Backend Automated Tests

```bash
cd backend
.venv/bin/pytest -v
```

### Frontend Unit Tests, Typecheck & Build

> **Build sequence rule:** Always **stop `npm run dev` before running `npm run build`**. Do not run the Next.js development server and production build concurrently against the same `.next/` directory.

```bash
cd frontend
npm test
npm run typecheck
npm run build
```

### Alembic & SQLite Integrity Verification

```bash
cd backend
.venv/bin/alembic current
.venv/bin/alembic heads
.venv/bin/python -c "
import sqlite3
conn = sqlite3.connect('file:vaidh.db?mode=ro', uri=True)
print('PRAGMA foreign_key_check:', conn.execute('PRAGMA foreign_key_check').fetchall())
conn.close()
"
```

Expected: single head `0008_ai_intelligence (head)` and `PRAGMA foreign_key_check: []`.

---

## 9. Troubleshooting

| Symptom | Likely Cause | Fix |
| --- | --- | --- |
| `Storage encryption key not configured` | Key file missing and `VAIDH_STORAGE_KEY_B64` unset. | Run `.venv/bin/python -m app.services.storage --generate-key` from `backend/`. |
| Login succeeds in curl but not browser / cookies not sent | Origin mismatch or cross-site URL difference (`127.0.0.1` vs `localhost`). | Access frontend at `http://localhost:3000` matching `VAIDH_FRONTEND_ORIGIN`. |
| WebSocket closes immediately with `4401` | Missing/expired session or mismatched `Origin` header. | Sign in again and ensure `VAIDH_FRONTEND_ORIGIN` matches the browser origin exactly. |
| Nested `backend/backend/vaidh.db` created | `VAIDH_DATABASE_URL` set to `sqlite:///./backend/vaidh.db` while running inside `backend/`. | Use `sqlite:///./vaidh.db` (matches `.env.example`). |
| Next.js build error or corrupted `.next/` cache | `npm run build` ran while `npm run dev` was still running. | Stop `npm run dev`, delete `frontend/.next`, and re-run `npm run build`. |
| `npm test` fails on `--experimental-strip-types` | Node.js version older than 20 / without type-stripping support. | Use Node.js 22+ / 26+ (verified on Node `v26.5.0`). |
| Seeded documents missing after `--reset` | `seed.py --reset` intentionally clears DB rows only and does not re-import source files. | Run `.venv/bin/python -m app.import_sources --import-db` from `backend/`. |
