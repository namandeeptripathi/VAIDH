# VAIDH — Legal Document Collaboration Workspace

VAIDH is a multi-firm workspace for managing confidential legal documents and collaborating on matter-specific drafts. It combines firm and matter isolation, encrypted-at-rest storage, structured editing with immutable revision history, partner-approved three-way merges, metadata-only realtime updates, and a deterministic local AI drafting prototype.

**Deployed URLs (configured in repository; live availability not re-verified in this audit):**
- Frontend (Vercel): `https://vaidh-kappa.vercel.app`
- Backend API (Render): `https://vaidh.onrender.com`
- Backend readiness probe: `https://vaidh.onrender.com/api/v1/health/ready`

> **Implementation note:** No external generative LLM, Redis, Kafka, cloud object storage, or outbound email provider is required to run VAIDH locally.

---

## 1. Problem Statement

Legal teams collaborate across firms, clients, matters, and external reviewers on sensitive agreements that evolve through multiple amendments. Email attachments and generic file-sharing tools risk:

- Cross-firm or unassigned-matter data leakage.
- Silent overwrites of source agreements or earlier draft revisions.
- Unapproved wording entering final agreements.
- Stale saves during concurrent editing or temporary network disconnects.
- Unverified automated edits modifying legal text without human review or source grounding.

VAIDH addresses these risks with backend-enforced authorization, application-layer AES-256-GCM encryption at rest, immutable revision and merge records, explicit approval hash binding, metadata-only WebSocket sync, and human-reviewed AI suggestions.

---

## 2. Roles & Main Workflows

All permissions are enforced server-side from live database memberships on every request. Hiding UI controls is not an authorization boundary.

| Role | Permitted Capabilities |
| --- | --- |
| **Partner (`partner`)** | Read, search, comment, download, upload, edit drafts/branches, request reviews, approve reviews, execute merges, and manage matter members and invitations. |
| **Editor (`editor`)** | Read, search, comment, download, upload, edit drafts/branches, request reviews, and use AI drafting assistance. Cannot approve reviews, execute merges, or manage members. |
| **Invited Reviewer (`invited_reviewer`)** | Read, search, comment, download, and use read-only AI actions on assigned matters only. Cannot upload, edit, branch, request reviews, approve, or merge. |

### Core Capabilities

- **Firm, client & matter workspaces:** Multi-firm onboarding, workspace creation (`POST /api/v1/workspaces`), client/matter creation, live membership checks, and non-disclosing `404` responses for cross-firm or unassigned access (`403` for insufficient role on an assigned matter).
- **Secure document repository & preview:** `.pdf` and `.docx` upload validation (magic bytes, structure parsing, zip-bomb guards), AES-256-GCM encryption at rest, encrypted extracted text for authorized search, inline PDF/structured DOCX preview, RFC 5987 downloads, and block/revision-linked source references.
- **Structured editing & immutable revision history:** Working documents separated from immutable uploaded originals; stable `block_id` JSON content (rendered with TipTap in the frontend); AES-256-GCM encrypted immutable revisions; optimistic concurrency (CAS) with `idempotency_key` replay protection.
- **Branching, review, approval & three-way merge:** Named branches, review requests pinned to exact source/target revisions, partner approval bound to `resolved_content_sha256`, block-level three-way merge with explicit conflict resolution, and immutable merge records.
- **Realtime collaboration & presence:** Authenticated, `Origin`-checked, metadata-only WebSocket sync (`sync_seq`, `revision_saved`, `branch_created`, `branch_merged`, `comment_updated`, `reference_updated`, `review_updated`), live revocation checks, and read-only presence.
- **Tab-scoped offline recovery:** Strictly in-memory pending save buffer preserving unsaved blocks, `base_revision_id`, and `idempotency_key` while the tab stays open. No legal content or session tokens are stored in `localStorage`, `sessionStorage`, or `IndexedDB`.
- **AI-assisted document tools (deterministic local prototype):** In-process Python rule engine (`local_deterministic`) behind `AIServiceProtocol` supporting `rewrite_text`, `summarize_document`, `identify_issues`, and `compare_versions` with context allowlists, prompt-injection warnings, explicit accept/reject/undo, and `Cache-Control: no-store`. *(Not a generative LLM.)*

---

## 3. Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | Next.js 15 (App Router, `next ^15.1.0`), React 19, TypeScript 5.7, TipTap (`@tiptap/react ^3.35.3`) |
| **Backend** | Python 3.11+ (tested/CI on 3.12), FastAPI (`>=0.115.0,<1.0.0`), Uvicorn, SQLAlchemy 2.x, Pydantic v2, Alembic |
| **Database** | SQLite (local dev: WAL, `PRAGMA foreign_keys = ON`, `busy_timeout = 5000`); PostgreSQL 17 (`psycopg[binary] >=3.2.0,<4.0.0`) in production and CI |
| **Authentication & Security** | Argon2id (`argon2-cffi`), SHA-256 hashed opaque session tokens (`HttpOnly` cookies), HMAC-SHA256 session-bound CSRF tokens (`X-CSRF-Token`), AES-256-GCM (`cryptography`) with purpose-bound AAD and multi-key ring |
| **Document Processing** | `pypdf >=7.2.0`, `python-docx >=1.1.0` |
| **Realtime** | FastAPI WebSockets with `Origin` validation, live auth checks, and metadata-only events |
| **Testing & CI** | `pytest` + `httpx` (SQLite & PostgreSQL 17 integration), Node `--experimental-strip-types --test`, Playwright E2E, GitHub Actions (`.github/workflows/ci.yml`) |
| **Deployment** | Live config: Vercel frontend + Render backend (`render.yaml`). Reference self-hosted config: `docker-compose.prod.yml` + `deploy/nginx/vaidh.conf` |

---

## 4. Architecture at a Glance

```text
VAIDH/
├── backend/                  # FastAPI API (/api/v1), services, models, Alembic (0001–0010), tests
├── frontend/                 # Next.js App Router UI, same-origin /api/v1 proxy, unit & E2E tests
├── deploy/nginx/             # Reference Nginx reverse-proxy & TLS configuration
├── sample_data/              # Fictional assignment seed_data.json, source_manifest.json, 9 source files
├── docs/                     # Canonical technical, security, deployment & operations docs
├── submission/               # Curated evaluator-facing submission package
├── scripts/                  # Developer utility script (reset_db.sh)
├── docker-compose.prod.yml   # Reference single-host production Compose topology
└── render.yaml               # Render Blueprint for single-worker backend deployment
```

The backend exposes versioned REST routes under `/api/v1` (auth, workspaces, matters, documents, editor, branching/reviews/merges, AI, health/readiness/metrics) and WebSockets under `/api/v1/ws/`. The frontend routes browser API calls through its same-origin `/api/v1/:path*` rewrite proxy (`frontend/next.config.ts`) so `HttpOnly` cookies stay first-party on the frontend origin.

See [ARCHITECTURE_OVERVIEW.md](ARCHITECTURE_OVERVIEW.md) for diagrams and data flows.

---

## 5. Quick Start (Local Development)

**Prerequisites:** Python 3.11+ (CI uses 3.12), `uv` (or `venv`/`pip`), Node.js 20+ (CI and Dockerfiles use Node 22), and npm.

```bash
# 1. Optional local environment overrides
cp .env.example .env

# 2. Backend setup (SQLite + local encrypted filesystem storage)
cd backend
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m app.services.storage --generate-key
.venv/bin/alembic upgrade head
.venv/bin/python -m app.seed
.venv/bin/python -m app.import_sources --import-db
.venv/bin/uvicorn app.main:app --reload --port 8000
```

In a second terminal:

```bash
cd frontend
npm install
npm run dev   # http://localhost:3000
```

For full environment variables, Docker/production configuration, database reset, PostgreSQL testing, and troubleshooting, see [SETUP_AND_EVALUATION.md](SETUP_AND_EVALUATION.md).

---

## 6. Seeded Demo Accounts (Local Development)

`python -m app.seed` loads the fictional accounts from `sample_data/seed_data.json`. All local seeded users share the password configured in `VAIDH_DEMO_PASSWORD` (do not commit real passwords; `.env.example` provides a local-only placeholder).

| User ID | Name | Email | Firm | Matter Access & Role |
| --- | --- | --- | --- | --- |
| `A-PARTNER` | Maya Sen | `maya@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`partner`), `A-RESTRICTED-002` (`partner`) |
| `A-EDITOR-1` | Arjun Rao | `arjun@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`editor`), `A-RESTRICTED-002` (`editor`) |
| `A-EDITOR-2` | Nisha Verma | `nisha@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`editor`) |
| `A-REVIEWER` | Kabir Das | `kabir@reviewer.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`invited_reviewer`) |
| `B-MEMBER` | Leena Shah | `leena@iyermenon.example` | `Iyer & Menon Associates` (`FIRM-B`) | `B-MATTER-001` (`partner`) |

In production (`VAIDH_ENV=production`), `VAIDH_DEMO_MODE_ENABLED` defaults to `false`: demo seeding, database reset (`--reset`), and demo-password authentication are disabled, and setting `VAIDH_DEMO_PASSWORD` is rejected at startup.

---

## 7. Testing & Evaluation

```bash
# Backend unit/API/security suite (SQLite) — 302 tests collected across backend/tests/
cd backend && .venv/bin/pytest -v

# Frontend unit tests (91 test cases), typecheck, and production build
# Stop `npm run dev` before running `npm run build`
cd frontend
npm test
npm run typecheck
npm run build
```

Optional checks:
- PostgreSQL 17 integration & backup recovery tests run in CI (`.github/workflows/ci.yml`) via `VAIDH_TEST_POSTGRES_URL` and `VAIDH_TEST_POSTGRES_RESTORE_URL`.
- Playwright browser E2E suite (11 test cases) is configured in `frontend/playwright.config.ts` (`npm run test:e2e`).
- Step-by-step evaluator scenarios: [FEATURE_WALKTHROUGH.md](FEATURE_WALKTHROUGH.md).

---

## 8. Security Highlights

- **Deny-by-default RBAC & non-disclosure:** Live firm and matter membership checks via `AuthorizationService`; `404` for cross-firm/unassigned resources, `403` for insufficient role.
- **Sessions, passwords & CSRF:** Argon2id password hashing, 256-bit opaque session tokens stored as SHA-256 digests in DB, `HttpOnly` cookies (`Secure` required in production), `Origin`/`Referer` checks, and session-bound HMAC-SHA256 `X-CSRF-Token` validation on mutations.
- **Application-layer encryption at rest:** AES-256-GCM with fresh 96-bit nonces and purpose-bound AAD for file blobs, extracted text, revisions, comments, references, review notes, merge resolutions, and sensitive AI records; multi-key decryption ring via `VAIDH_STORAGE_PREVIOUS_KEYS_JSON`.
- **Immutable history & CAS:** SQLAlchemy `before_update` guards on `DocumentRevision`, `ReviewApproval`, and `MergeRecord`; conditional updates, approval hash binding, and idempotency keys.
- **Realtime & upload hardening:** `Origin`-checked, metadata-only WebSockets with live revocation checks; strict PDF/DOCX magic-byte and zip-bomb guards; `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, and RFC 5987 `Content-Disposition`.
- **CI security checks:** `uv lock --check`, `pip-audit`, `npm audit --audit-level=moderate`, Docker image builds, and Compose validation in `.github/workflows/ci.yml`.

See [SECURITY_AND_ENGINEERING.md](SECURITY_AND_ENGINEERING.md) for the full control breakdown and limitations.

---

## 9. Known Limitations & Boundaries

- **Deterministic local AI engine:** Rule-based Python implementation behind `AIServiceProtocol` — not a generative LLM.
- **Single-process in-memory realtime & rate limiting:** `RealtimeHub` and `SlidingWindowRateLimiter` store state in process memory. Production must run **1 backend worker / 1 replica** until an external broker/store is introduced.
- **Selected-field encryption, not full-database encryption:** Sensitive content and blobs are AES-256-GCM encrypted, while relational metadata (IDs, filenames, firm/client/matter names, user emails, hashes, audit metadata) remains plaintext.
- **Tab-lifetime offline buffer:** Pending edits live strictly in memory and do not survive tab closure or browser crash.
- **No outbound email provider:** Password reset tokens (`password_reset_tokens`) and invitations are persisted and verified server-side, but no SMTP/email service is wired.
- **No external KMS or automated batch key-retirement tool:** Keys are injected via runtime environment variables; historical keys must remain configured until all referencing objects are re-encrypted.
- **No external observability/alerting stack or automated backup cron** provisioned in this repository.

See [TECHNICAL_DECISIONS_AND_LIMITATIONS.md](TECHNICAL_DECISIONS_AND_LIMITATIONS.md) for trade-offs and future work.

---

## 10. Documentation Map

| Document | Purpose |
| --- | --- |
| [SETUP_AND_EVALUATION.md](SETUP_AND_EVALUATION.md) | Prerequisites, env vars, migrations (`0001`–`0010`), seeding, testing, Docker & production config |
| [SECURITY_AND_ENGINEERING.md](SECURITY_AND_ENGINEERING.md) | Auth, CSRF, RBAC, AES-256-GCM encryption, key rotation, CI checks & limitations |
| [ARCHITECTURE_OVERVIEW.md](ARCHITECTURE_OVERVIEW.md) | System architecture, Mermaid diagrams, and data flows |
| [FEATURE_WALKTHROUGH.md](FEATURE_WALKTHROUGH.md) | Guided walkthrough of evaluator workflows |
| [TECHNICAL_DECISIONS_AND_LIMITATIONS.md](TECHNICAL_DECISIONS_AND_LIMITATIONS.md) | Trade-offs, ADRs, and future improvements |
| [SUBMISSION_CHECKLIST.md](SUBMISSION_CHECKLIST.md) | Submission package checklist |
| [../docs/PRODUCTION_DEPLOYMENT.md](../docs/PRODUCTION_DEPLOYMENT.md) | Production deployment guide (Docker/Nginx & Render/Vercel) |
| [../docs/OPERATIONS_RUNBOOK.md](../docs/OPERATIONS_RUNBOOK.md) | Observability endpoints, backup module, and operational runbooks |
