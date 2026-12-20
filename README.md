# VAIDH — Legal Document Collaboration Workspace

VAIDH is a multi-firm legal document collaboration workspace built for the **Exploration Lab, IIT Kanpur Full Stack Developer Intern** assignment.

> **Current Status:** **Milestones 1–7 Complete; Milestone 8 Documentation & Submission Package Ready.** No generative LLM, Redis, Kafka, cloud storage, or paid external APIs are required to run or evaluate VAIDH locally.

---

## 1. Problem VAIDH Addresses

Legal teams routinely collaborate across firms, clients, matters, and external reviewers using sensitive drafts that evolve through multiple amendments. Ad-hoc file sharing and generic document tools risk:
- Accidental cross-firm or unassigned-matter data leakage.
- Silent overwrites of source agreements or earlier draft revisions.
- Unapproved edits entering final agreements.
- Stale edits during concurrent drafting or temporary network disconnects.
- Unverified AI edits modifying legal wording without human review or source grounding.

VAIDH addresses these risks with backend-enforced tenant isolation, encrypted-at-rest storage, immutable revision DAGs, partner-approved three-way merges, non-authoritative metadata-only realtime sync, and human-reviewed AI suggestions.

---

## 2. Product Vision & Intended Users

VAIDH is designed for law firms and legal review teams managing confidential matters:
- **Partners (`partner`):** Full matter access, member/invitation management, editing, review approval, and merge execution.
- **Editors (`editor`):** Upload source documents, create/edit working drafts and branches, submit review requests, and use AI drafting assistance. Cannot approve reviews, execute merges, or manage members.
- **Invited Reviewers (`invited_reviewer`):** Read, search, comment, download, and use read-only AI actions on assigned matters only. Cannot upload, edit, branch, request reviews, approve, or merge.

---

## 3. Core Capabilities

- **Firm & matter workspaces with RBAC:** Deny-by-default authorization checking live firm and matter memberships on every request; non-leaking `404` for cross-firm/unassigned access and `403` for insufficient role permissions.
- **Secure document storage, preview & source references:** `.pdf` and `.docx` upload validation (magic bytes, structure, zip-bomb guard), AES-256-GCM encryption at rest, encrypted extracted text for authorized search, inline PDF/structured DOCX preview, RFC 5987 downloads, and revision/block-linked source references.
- **Structured editing & immutable revision history:** Separate editable working documents from immutable uploaded originals; stable `block_id` structured JSON content; AES-256-GCM encrypted immutable revisions; optimistic concurrency (CAS) with `idempotency_key` replay protection.
- **Branching, review, approval & three-way merge:** Named branches, review lifecycle tied to exact source/target revisions, partner approval bound to `resolved_content_sha256`, block-level three-way merge with explicit conflict resolution, and immutable merge records.
- **Realtime collaboration & presence:** Authenticated, Origin-checked metadata-only WebSocket sync (`sync_seq`, `revision_saved`, `branch_created`, `branch_merged`, `comment_updated`, `reference_updated`, `review_updated`), live recipient revocation checks, and read-only reviewer presence.
- **Tab-scoped offline recovery:** Strictly in-memory pending save buffer (zero legal content in `localStorage`/`sessionStorage`/`IndexedDB`) preserving unsaved blocks, `base_revision_id`, and `idempotency_key` across disconnects while the tab stays open.
- **AI-assisted document intelligence (deterministic local prototype):** Zero-network Python rule engine (`local_deterministic`) behind `AIServiceProtocol` supporting `rewrite_text`, `summarize_document`, `identify_issues`, and `compare_versions` with context allowlists, prompt-injection warnings, attempt fencing, explicit human accept/reject/undo, and `Cache-Control: no-store`. *(Not a generative LLM.)*

---

## 4. Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | Next.js 15 (App Router), React 19, TypeScript 5.7 |
| **Backend** | Python 3.11+ (tested on 3.12), FastAPI, SQLAlchemy 2.x, Pydantic v2, Alembic |
| **Database** | SQLite (local dev; `PRAGMA foreign_keys = ON`, WAL mode, `busy_timeout = 5000`) |
| **Security** | Argon2id (`argon2-cffi`), SHA-256 hashed opaque session tokens (`HttpOnly` + `SameSite=Lax`), AES-256-GCM (`cryptography`) with purpose-bound AAD |
| **Document Parsing** | `pypdf` (PDF), `python-docx` (DOCX) |
| **Testing** | `pytest` + `httpx` / FastAPI `TestClient` (backend); Node `--experimental-strip-types --test` (frontend) |

---

## 5. Architecture Overview

- `frontend/` — Next.js App Router UI with typed API client (`credentials: "include"`, `cache: "no-store"`), WebSocket hook, and in-memory offline buffer.
- `backend/` — FastAPI REST + WebSocket API (`/api/v1`), centralized `AuthorizationService`, SQLAlchemy ORM models, Alembic migrations (`0001`–`0008`), repeatable seed/import CLIs, deterministic local AI service, and pytest suite.
- `sample_data/` — Authoritative assignment `seed_data.json`, `ai_cases.json`, `source_manifest.json`, and 9 source documents under `sample_data/sources/`.
- `docs/` — Canonical technical, security, setup, walkthrough, and ADR documentation.
- `submission/` — Clean evaluator-facing documentation package mirroring canonical docs plus `SUBMISSION_CHECKLIST.md`.
- `scripts/` — Helper script (`reset_db.sh`).

See [docs/ARCHITECTURE_OVERVIEW.md](docs/ARCHITECTURE_OVERVIEW.md) for architecture diagrams and end-to-end data flows.

---

## 6. Quick Start (Prerequisites, Install & Run)

**Prerequisites:** Python 3.11+ (tested on 3.12 via `uv`) and Node.js 20+ (frontend unit tests use Node's `--experimental-strip-types`).

```bash
# 1. Environment config (optional local overrides)
cp .env.example .env

# 2. Backend setup
cd backend
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# 3. Generate local AES-256-GCM storage key outside the repository (~/.vaidh/vaidh_storage.key, mode 0600)
.venv/bin/python -m app.services.storage --generate-key

# 4. Migrate database, seed accounts/matters, and import encrypted sample source files
.venv/bin/alembic upgrade head
.venv/bin/python -m app.seed
.venv/bin/python -m app.import_sources --import-db

# 5. Start backend API (http://localhost:8000)
.venv/bin/uvicorn app.main:app --reload --port 8000
```

In a second terminal:

```bash
cd frontend
npm install
npm run dev   # http://localhost:3000
```

Key environment variables (from `.env.example`):
- `VAIDH_DATABASE_URL` (default in `.env.example`: `sqlite:///./vaidh.db`, resolved relative to `backend/`)
- `VAIDH_FRONTEND_ORIGIN` (default: `http://localhost:3000`)
- `VAIDH_DEMO_PASSWORD` (default local dev value in `.env.example`)
- `VAIDH_STORAGE_ROOT` / `VAIDH_STORAGE_KEY_FILE` (default: `~/.vaidh/storage` and `~/.vaidh/vaidh_storage.key`)
- `NEXT_PUBLIC_API_BASE_URL` (default: `http://localhost:8000`)

Full clean-checkout and troubleshooting guide: [docs/SETUP_AND_EVALUATION.md](docs/SETUP_AND_EVALUATION.md).

---

## 7. Demo Accounts (Authoritative Seed Data)

All local demo accounts use the password set in `VAIDH_DEMO_PASSWORD` (`.env.example` default: `vaidh-local-demo-pass`, hashed with Argon2id in SQLite). Local prototype credentials only — do not reuse for real accounts.

| User ID | Name | Email | Firm | Matter Access |
| --- | --- | --- | --- | --- |
| `A-PARTNER` | Maya Sen | `maya@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`partner`), `A-RESTRICTED-002` (`partner`) |
| `A-EDITOR-1` | Arjun Rao | `arjun@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`editor`), `A-RESTRICTED-002` (`editor`) |
| `A-EDITOR-2` | Nisha Verma | `nisha@mehtarao.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`editor`) |
| `A-REVIEWER` | Kabir Das | `kabir@reviewer.example` | `Mehta & Rao Legal` (`FIRM-A`) | `A-ACQ-001` (`invited_reviewer`) |
| `B-MEMBER` | Leena Shah | `leena@iyermenon.example` | `Iyer & Menon Associates` (`FIRM-B`) | `B-MATTER-001` (`partner`) |

---

## 8. Testing & Verification

```bash
# Backend automated test suite (104 tests passing in M7 closure baseline)
cd backend && .venv/bin/pytest -v

# Frontend unit tests (16 tests), typecheck, and production build
# Note: stop `npm run dev` before running `npm run build`
cd frontend
npm test
npm run typecheck
npm run build
```

Health check: `GET http://localhost:8000/api/v1/health`

---

## 9. Important Security Design Decisions

- **Deny-by-default authorization** evaluated from live DB rows on every HTTP request and WebSocket connect/ping/sync/presence/broadcast.
- **Cross-firm non-disclosure:** unauthorized or unassigned matter/document access returns `404 Not Found` (`"Resource not found."`).
- **AES-256-GCM at rest with purpose-bound AAD** for private file blobs, extracted text, revisions, comments, references, review comments/approval notes, merge resolutions, and all sensitive AI fields; keys live outside the repository.
- **Immutable history & CAS:** SQLAlchemy `before_update` listeners prevent updates to `DocumentRevision`, `ReviewApproval`, and `MergeRecord`; saves and merges use atomic conditional updates and idempotency keys.
- **Zero browser storage for legal content:** No `localStorage`, `sessionStorage`, or `IndexedDB` caching of document text or tokens.
- **Metadata-only WebSockets** with exact `Origin` CSWSH protection and `Cache-Control: no-store` on sensitive REST and AI error responses.

Detailed security posture: [docs/SECURITY_AND_ENGINEERING.md](docs/SECURITY_AND_ENGINEERING.md).

---

## 10. Known Limitations

- **Local deterministic AI prototype:** Rule-based Python engine behind `AIServiceProtocol` — not a generative LLM.
- **Single-process in-memory `RealtimeHub`:** Does not synchronize across multiple backend worker processes without an external broker.
- **Tab-lifetime offline buffer:** Pending edits live strictly in memory (zero browser storage) and do not survive tab closure or browser crash.
- **SQLite metadata file:** Sensitive text columns and file blobs are AES-256-GCM encrypted, but non-sensitive SQLite metadata (IDs, filenames, firm/matter names, emails, audit metadata) remains plaintext; SQLite itself is not full-database encrypted.
- **No auth endpoint rate limiting / no TLS termination** in the local dev server.
- **Verification scope:** All automated backend (`104`), frontend (`16`), typecheck, build, and migration checks pass; automated browser-level E2E and multi-threaded lock stress tests have not been executed.

Full trade-off breakdown: [docs/TECHNICAL_DECISIONS_AND_LIMITATIONS.md](docs/TECHNICAL_DECISIONS_AND_LIMITATIONS.md).

---

## 11. Documentation Index

| Document | Purpose |
| --- | --- |
| [docs/SETUP_AND_EVALUATION.md](docs/SETUP_AND_EVALUATION.md) | Clean-checkout setup, env vars, key init, migration, seeding, testing, troubleshooting |
| [docs/ARCHITECTURE_OVERVIEW.md](docs/ARCHITECTURE_OVERVIEW.md) | System architecture, Mermaid diagrams, and data flows |
| [docs/SECURITY_AND_ENGINEERING.md](docs/SECURITY_AND_ENGINEERING.md) | Security controls, encryption, authorization, and production hardening limits |
| [docs/FEATURE_WALKTHROUGH.md](docs/FEATURE_WALKTHROUGH.md) | Practical step-by-step walkthrough of all 6 evaluator workflows |
| [docs/TECHNICAL_DECISIONS_AND_LIMITATIONS.md](docs/TECHNICAL_DECISIONS_AND_LIMITATIONS.md) | Architectural trade-offs, ADR links, verified vs. unverified items, future work |
| [docs/architecture/DECISIONS.md](docs/architecture/DECISIONS.md) | Historical Architecture Decision Records (`ADR-001`–`ADR-013`) |
| [docs/ai/](docs/ai/) | AI system spec, context schema, actions, guardrails, review workflow, and evaluation |
| [docs/milestone8_report.md](docs/milestone8_report.md) | Milestone 8 documentation audit & submission-readiness report |

---

## 12. Future Improvements

- External pub/sub broker (e.g., Redis/PostgreSQL LISTEN-NOTIFY) behind `RealtimeBroker` for multi-worker deployments.
- Migration from SQLite to PostgreSQL with managed KMS/HSM encryption keys and full-disk/database encryption.
- Auth endpoint rate limiting, account lockout, and dedicated CSRF token option for cross-site deployments.
- Optional pluggable LLM provider implementing `AIServiceProtocol` behind the existing guardrail and human-review layer.
- Automated Playwright browser E2E suite and parallel concurrency stress tests.

---

## 13. Submission Notes

The `submission/` directory contains a clean, evaluator-ready documentation package mirroring the canonical files in `docs/` plus `submission/SUBMISSION_CHECKLIST.md`. Canonical source documents remain in root `README.md` and `docs/`. No secrets, `.env` files, private keys, SQLite `.db` files, `.venv`, `node_modules`, `.next`, caches, or the original assignment ZIP are included in `submission/`.
