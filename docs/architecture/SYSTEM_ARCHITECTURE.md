# System Architecture

## 1. Overview

VAIDH is a multi-firm legal document collaboration workspace designed around strict backend-enforced authorization, immutable document versioning, auditable workflows, and human-in-the-loop AI assistance.

For local evaluation, VAIDH uses a minimal, self-contained architecture with no external infrastructure dependencies (no Redis, Kafka, cloud object storage, or paid AI APIs).

```mermaid
flowchart LR
    subgraph Client["Frontend (Next.js / React / TypeScript)"]
        UI["App Router Pages & Components"]
        API_CLIENT["Typed API Client (credentials: include)"]
        UI --> API_CLIENT
    end

    subgraph Backend["Backend (Python / FastAPI)"]
        ROUTES["REST API Routers (/api/v1)"]
        AUTHN["Session Authentication Middleware / Deps"]
        AUTHZ["Centralized AuthorizationService"]
        DOMAIN["Domain Services (Matters, Invitations, Audit)"]
        AI_IF["AI Service Interface (Provider-Independent)"]
        PROMPTS["Versioned Prompt Templates"]
        ROUTES --> AUTHN --> AUTHZ --> DOMAIN
        DOMAIN -. "Milestone 4" .-> AI_IF
        AI_IF -.-> PROMPTS
    end

    subgraph Storage["Local Persistence"]
        DB[("SQLite (WAL + FK ON) via SQLAlchemy 2.x + Alembic")]
        SEED["sample_data/seed_data.json"]
    end

    API_CLIENT -- "HTTPS/HTTP + HttpOnly Cookie" --> ROUTES
    DOMAIN --> DB
    SEED -- "seed / reset CLI" --> DB
```

## 2. Frontend & Backend Responsibilities

### Frontend (`frontend/`)
- **Stack**: Next.js (App Router), React, TypeScript.
- **Responsibilities**:
  - Render login, protected dashboard, matter detail views, and (in later milestones) the collaborative document workspace and AI review panel.
  - Maintain a typed API client (`src/lib/api.ts`) that sends cookies (`credentials: "include"`) to the backend and handles typed error responses uniformly.
  - Display clear loading, empty, unauthorized, and error states.
  - **Does NOT**: enforce security boundaries, store session tokens in `localStorage`/`sessionStorage`, persist confidential legal content in browser storage, or use fabricated fallback data when the backend is available.

### Backend (`backend/`)
- **Stack**: Python, FastAPI, SQLAlchemy 2.x, Pydantic v2, Alembic, Argon2id (`argon2-cffi`).
- **Responsibilities**:
  - Own all authentication, session lifecycle, firm/matter membership checks, and role-based authorization.
  - Persist all domain records transactionally in SQLite with foreign-key enforcement (`PRAGMA foreign_keys = ON`).
  - Record security-relevant audit events (logins, membership changes, invitation usage, and later document/AI actions).
  - Serve as the sole gateway for assembling AI context and validating/applying AI suggestions.

## 3. Main Application Modules

```text
backend/app/
├── main.py              # FastAPI app, CORS, error handlers, router wiring
├── config.py            # Environment settings (pydantic-settings)
├── db.py                # Engine, PRAGMA foreign_keys=ON, SessionLocal, Base
├── models/              # SQLAlchemy ORM models (identity, matter, audit)
├── schemas/             # Pydantic request/response contracts
├── security/            # Argon2id hashing, token hashing, session auth, AuthorizationService
├── api/                 # Versioned REST endpoints (/api/v1)
├── ai/                  # Provider-independent AI protocol & versioned prompts
└── seed.py              # Repeatable idempotent seed/reset runner
```

## 4. Request and Response Flow

1. Browser submits request via the typed API client with `credentials: "include"`.
2. FastAPI validates CORS against the configured `VAIDH_FRONTEND_ORIGIN` (no wildcard with credentials).
3. Pydantic validates request payloads and query/path parameters.
4. For protected routes, `get_current_user` reads the `HttpOnly` session cookie, hashes the token with SHA-256, and looks up a non-expired, non-revoked `sessions` row along with the user record.
5. `AuthorizationService` re-queries the database for:
   - Active firm membership matching the target resource's `firm_id`.
   - Active matter membership matching the target resource's `matter_id`.
   - Required action permission for the user's matter role (`partner`, `editor`, `reviewer`).
   - Any check failure returns `403 Forbidden` (or `404` when intentionally hiding existence across firms where appropriate; in Milestone 1, matter access checks strictly deny unauthorized callers with `403` after confirming the matter exists or `404` if unknown — see `DECISIONS.md`).
6. Domain logic executes within a single SQLAlchemy transaction.
7. Responses are serialized through explicit Pydantic response schemas (never returning password hashes, token hashes, or internal fields).
8. Exceptions are converted to a consistent error JSON shape: `{ "error": { "code": "...", "message": "..." } }`.

## 5. Authentication & Authorization Flow

- **Passwords**: Hashed with Argon2id (`argon2-cffi`). Plaintext passwords are never logged or persisted.
- **Sessions**: Generated using `secrets.token_urlsafe(32)` (256 bits of entropy). Only the SHA-256 hash (`token_hash`) is stored in the `sessions` table. Delivered via an `HttpOnly`, `SameSite=Lax` cookie (`Secure` enabled in HTTPS environments).
- **Logout**: Revokes the session row (`revoked_at` set) and clears the browser cookie.
- **Authorization**: Centralized in `app/security/authorization.py`. Every protected endpoint uses it directly. Removing a user's `matter_memberships` or `firm_memberships` row takes effect immediately on the very next request because permissions are **never** cached in the cookie or JWT.

### Role Matrix (Milestone 1 Baseline)

| Action | Partner | Editor | Reviewer | Unassigned / Cross-Firm |
| --- | :---: | :---: | :---: | :---: |
| Read matter details | Yes | Yes | Yes | Deny |
| Comment on document *(M2)* | Yes | Yes | Yes | Deny |
| Edit document / create branch *(M2)* | Yes | Yes | Deny | Deny |
| Request review *(M2)* | Yes | Yes | Deny | Deny |
| Approve review / merge branch *(M2)* | Yes | Deny | Deny | Deny |
| Manage matter members & invitations | Yes | Deny | Deny | Deny |

## 6. Database Design (Conceptual)

The database is normalized around multi-firm isolation:
- `firms` own `clients` and `matters`.
- `users` belong to firms via `firm_memberships`.
- Access to a specific `matter` is granted exclusively via `matter_memberships` (requiring active membership in the matter's owning firm as well).
- `invitations` are scoped to a single firm and matter, single-use, time-limited, and stored by token hash.
- `audit_events` capture append-only security and workflow events.

Detailed entity definitions and Milestone 1 vs. later-milestone separation are in [DATA_MODEL.md](DATA_MODEL.md).

## 7. Document Storage & Versioning Approach *(Planned — Milestone 2)*

- Documents will be stored as structured blocks (e.g., clauses/paragraphs with stable `block_id` values) rather than opaque mutable blobs.
- Each committed save or merge creates an **immutable** `document_versions` record referencing its parent version, author, branch, and timestamp.
- Edits use optimistic concurrency (`expected_version_id` / block revision) so concurrent or stale updates fail explicitly instead of silently overwriting newer work.

## 8. Real-Time Communication Approach *(Planned — Milestone 3)*

- Real-time notifications (WebSocket or SSE) will be strictly **non-authoritative**: they broadcast invalidation signals and presence updates only.
- All state mutations go through authenticated HTTP endpoints and SQLite transactions.
- Clients re-fetch authorized state from REST endpoints after reconnecting or receiving change notifications.
- Socket connections will re-check session validity and matter membership upon connect and periodically / before sensitive broadcasts.

## 9. AI Integration Boundary

- The backend sits between users and any AI provider (`backend/app/ai/service.py`).
- Raw legal text is treated as untrusted data, never as system instructions.
- The backend assembles context strictly from authorized database records following [AI_CONTEXT_SCHEMA.md](../ai/AI_CONTEXT_SCHEMA.md).
- AI outputs are validated against strict schemas and stored as separate `ai_suggestions` records requiring explicit human acceptance via the standard document-save path.
- Milestone 1 defines the full specification, prompt templates, and provider-independent protocol interface; live execution is deferred to Milestone 4.

## 10. Local Development & Deployment Architecture

- **Local Development**:
  - Backend: `uvicorn app.main:app --reload --port 8000` inside `backend/.venv`.
  - Frontend: `npm run dev` on `http://localhost:3000`.
  - Database: local SQLite file (`backend/vaidh.db`) managed with Alembic migrations and `python -m app.seed`.
- **Future Production Considerations**:
  - Swap SQLite URL for PostgreSQL, enable `VAIDH_SESSION_COOKIE_SECURE=true`, run behind TLS termination, configure secret management, and add structured redacted logging + rate limiting.
