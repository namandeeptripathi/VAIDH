# VAIDH — Security & Engineering Controls

This document audits the security controls, cryptographic design, authorization boundaries, CI checks, and known limitations in the current VAIDH repository.

> **Disclaimer:** VAIDH has not undergone a formal third-party penetration test or security certification. Passing automated tests or startup configuration validation does not certify production readiness.

Controls are labeled to distinguish:
- **Implemented** — present in current application code.
- **Tested** — covered by automated tests in `backend/tests/`, `frontend/tests/`, or `frontend/e2e/` (note: full suite was not re-executed during this documentation audit).
- **Design decision** — intentional architectural choice and trade-off.
- **Limitation** — known gap or operational constraint.

---

## 1. Authentication, Passwords & Session Lifecycle

- **Password hashing (*Implemented, Tested*):** Argon2id via `argon2-cffi` (`backend/app/security/passwords.py`). Password strength policy enforces 12–255 characters, at least one letter and one digit, non-blank, and not identical to the user's email address.
- **Opaque server-side sessions (*Implemented, Tested*):** 256-bit random tokens (`secrets.token_urlsafe(32)`) stored only as SHA-256 digests in the `sessions` table.
- **Cookie security (*Implemented, Tested*):** `HttpOnly`, configurable `SameSite` (`lax` default; `none` for cross-site Vercel ↔ Render deployments), and `Secure` (enforced `true` when `VAIDH_ENV=production`). Browser requests go through the frontend same-origin `/api/v1/:path*` proxy (`frontend/next.config.ts`) so cookies stay first-party.
- **Revocation (*Implemented, Tested*):** Logout sets `sessions.revoked_at` and disconnects matching WebSocket sessions. Password reset (`password_reset_tokens`, migration `0009_password_reset_tokens`) uses single-use hashed tokens and revokes active sessions upon confirmation.
- **Invitations (*Implemented, Tested*):** Firm- and matter-scoped, time-limited (`VAIDH_INVITATION_TTL_HOURS=48`), email-bound, single-use tokens stored as SHA-256 hashes. Acceptance uses conditional atomic updates (`WHERE used_at IS NULL`); cross-firm invitations are blocked.
- **Demo mode separation (*Implemented, Tested*):** When `VAIDH_ENV=production` and `VAIDH_DEMO_MODE_ENABLED=false` (default), `VAIDH_DEMO_PASSWORD` is rejected at startup, demo seeding/reset are disabled, and demo-password authentication is blocked. An explicit evaluation demo mode requires `VAIDH_DEMO_MODE_ENABLED=true` with a strong non-default password and `python -m app.provision_demo`.
- **Rate limiting (*Implemented, Limitation*):** Thread-safe, in-memory `SlidingWindowRateLimiter` (`backend/app/security/rate_limit.py`) protects login, registration, workspace/client/matter creation, invitations, and password reset endpoints. *Limitation:* state is process-local (not shared across multiple workers/replicas). `deploy/nginx/vaidh.conf` adds edge `limit_req` for login and password reset in the reference Compose topology.

---

## 2. CSRF & Origin Protection

- **HTTP CSRF protection (*Implemented, Tested*):** `csrf_protection_middleware` (`backend/app/main.py`) validates `Origin`/`Referer` against `VAIDH_FRONTEND_ORIGIN` for non-safe HTTP methods under `/api/v1/`. For cookie-authenticated mutations (excluding pre-auth login/register/password-reset paths), it also enforces a constant-time verified **session-bound HMAC-SHA256 CSRF token** (`X-CSRF-Token`, derived from the DB-only `session.token_hash` in `backend/app/security/csrf.py`).
- **Frontend token handling (*Design decision*):** The CSRF token is held strictly in memory (`frontend/src/lib/api.ts`) — never persisted to `localStorage` or `sessionStorage`.

---

## 3. Authorization & Tenant/Firm Isolation

- **Centralized RBAC (*Implemented, Tested*):** `AuthorizationService` (`backend/app/security/authorization.py`) checks live DB rows on every protected request: active `firm_memberships`, active `matter_memberships`, and explicit action permission in `ROLE_PERMISSIONS`.
- **Non-disclosure policy (*Design decision, Tested*):** Missing, cross-firm, or unassigned matter/document access returns `404 Not Found` (`"Resource not found."`) and writes a denied audit event. Active matter members lacking role permission receive `403 Forbidden`.
- **Roles:**
  - `partner`: `read`, `comment`, `download`, `search`, `upload`, `edit`, `branch.create`, `review.request`, `approve`, `merge`, `members.manage`.
  - `editor`: `read`, `comment`, `download`, `search`, `upload`, `edit`, `branch.create`, `review.request`.
  - `invited_reviewer`: `read`, `comment`, `download`, `search` (read-only AI actions permitted; `rewrite_text`, edit, approve, and merge denied).
- **Workspace creation invariant (*Implemented, Tested*):** `POST /api/v1/workspaces` always generates a new server-side `firm_id` and assigns the creator `partner` atomically; it cannot attach a user to an existing firm.
- **Legacy compatibility routes (*Implemented*):** `edit-check`, `approve-check`, and `merge-check` remain mounted in `backend/app/api/matters.py` as authorization-guard endpoints.

---

## 4. Document Storage & Encryption at Rest

- **Algorithm (*Implemented, Tested*):** **AES-256-GCM** authenticated encryption (`cryptography`) using fresh 96-bit CSPRNG nonces and purpose-bound Additional Authenticated Data (AAD) to prevent ciphertext swapping across records, matters, or firms.

| Data Asset | Storage Location | AAD Purpose Binding |
| --- | --- | --- |
| Document file blobs | Local `~/.vaidh/storage/<uuid>.enc` (`filesystem` dev mode) or `document_blobs.ciphertext` BYTEA (`database` prod mode, migration `0010`) | `{document_id}:{matter_id}:{firm_id}` |
| Extracted document text | `documents.extracted_text_ciphertext_b64` | `extracted_text:{document_id}:{matter_id}:{firm_id}` |
| Editable revision snapshots | `document_revisions.content_ciphertext_b64` | `document_revision:{revision_id}:{editable_document_id}:{matter_id}:{firm_id}` |
| Document comments | `document_comments.body_ciphertext_b64` | `document_comment:{comment_id}:...` |
| Reference notes | `document_references.note_ciphertext_b64` | `document_reference:{ref_id}:...` |
| Review comments & approval notes | `review_comments` / `review_approvals` | `review_comment:...` / `review_approval_note:...` |
| Merge conflict resolutions | `merge_records.resolution_ciphertext_b64` | `merge_resolution:...` |
| AI instructions, requests, suggestions & feedback | `ai_*` tables | `ai_instruction_*`, `ai_request_instruction`, `ai_suggestion_result`, `ai_feedback_note` |

- **Storage backends (*Implemented, Tested*):**
  - Local dev/test defaults to `VAIDH_STORAGE_BACKEND=filesystem` (atomic temp-file + `os.replace`, `fcntl.flock` backup quiescence lock).
  - Production requires `VAIDH_STORAGE_BACKEND=database` (durable ciphertext in `document_blobs` BYTEA); ephemeral filesystem storage is rejected at startup.
- **Key management & rotation (*Implemented, Limitation*):**
  - Active key is supplied via `VAIDH_STORAGE_KEY_B64` (mandatory in production; no fallback to key files) and identified by `VAIDH_STORAGE_KEY_ID` (cannot be `local-dev-key-1` in production).
  - Historical decryption keys are configured via `VAIDH_STORAGE_PREVIOUS_KEYS_JSON` (`key_id` → 32-byte base64 key). Each object decrypts strictly with its stored `*_key_id`; missing keys raise `UnknownKeyError`.
  - Controlled re-encryption helpers exist (`reencrypt_blob_file()`, `reencrypt_scoped_text()`), with integrity round-trip checks before atomic replacement.
  - *Limitation:* No external KMS/HSM integration and no automated fleet-wide batch re-encryption/key-retirement orchestrator exist. Retain historical keys until every referencing record/blob is re-encrypted and verified.
- **Integrity checks (*Implemented, Tested*):** Decrypted blob reads/downloads verify SHA-256 checksum against `documents.sha256_checksum`.
- **Not full-database encryption (*Limitation*):** Relational metadata (IDs, filenames, firm/client/matter names, emails, hashes, audit metadata) remains plaintext in SQLite/PostgreSQL.

---

## 5. Immutability, Concurrency & Idempotency

- **Immutable records (*Implemented, Tested*):** SQLAlchemy `before_update` event listeners block updates to `DocumentRevision` (`backend/app/models/editor.py`), `ReviewApproval`, and `MergeRecord` (`backend/app/models/branching.py`).
- **Atomic CAS updates (*Implemented, Tested*):** Revision saves, branch edits, merge execution, and AI suggestion acceptance use conditional `UPDATE ... WHERE` checks verifying expected head revision ID and active branch status.
- **Approval hash binding (*Implemented, Tested*):** Partner approvals bind to `resolved_content_sha256`; merge execution rejects mismatched payloads, and new branch edits supersede prior approvals.
- **Idempotent replay (*Implemented, Tested*):** Duplicate saves/merges with matching `idempotency_key` and payload return `200 OK` with `replayed=True`; reusing a key with different payload returns `409 idempotency_key_mismatch`.

---

## 6. Input Validation, Headers, Error Handling & Audit Logging

- **Upload validation (*Implemented, Tested*):** `backend/app/services/validation.py` enforces `.pdf`/`.docx` allowlist, magic-byte signatures (`%PDF-`, `PK\x03\x04`), parser validation (`pypdf`, `python-docx`), 10 MiB default upload limit, 50 MiB uncompressed DOCX cap, 100× compression-ratio zip-bomb guard (for archives ≥ 1 MiB uncompressed), negative entry-size checks, and filename sanitization.
- **Response headers (*Implemented, Tested*):** `X-Content-Type-Options: nosniff`, `Cache-Control: no-store` on document/editor/branching/AI endpoints (including AI error responses), and RFC 5987 `Content-Disposition` with `filename*=UTF-8''...` (`backend/app/api/documents.py`).
- **Error sanitization (*Implemented, Tested*):** Global handlers in `backend/app/main.py` return `{"error": {"code": ..., "message": ...}}` for `HTTPException`, `RequestValidationError` (`422`), and unhandled `Exception` (`500`) without exposing stack traces, SQL, paths, or document text.
- **Browser storage & XSS (*Implemented, Verified by grep*):** Zero `localStorage`, `sessionStorage`, `IndexedDB`, or `dangerouslySetInnerHTML` usage in `frontend/src/` (only comments referencing the policy).
- **Audit logging (*Implemented, Tested*):** `audit_events` records auth events, membership changes, invitations, denials, workspace creation, uploads, previews, downloads, revisions, branches, reviews, merges, and AI actions with metadata only.

---

## 7. Realtime Security & Authorization Boundaries

- **WebSocket handshake & CSWSH (*Implemented, Tested*):** `backend/app/realtime/ws.py` validates exact `Origin` match against `VAIDH_FRONTEND_ORIGIN` before `accept()`, verifies the `HttpOnly` session cookie against DB hash, and checks live `MatterAction.READ` permission (closing with `4401`/`4403`/`4404` without leaking cross-firm existence).
- **Continuous re-authorization (*Implemented, Tested*):** Session and membership are re-checked on `ping`, `sync`, `presence_update`, and before delivering each broadcast (`build_delivery_auth_check`).
- **Metadata-only payloads (*Implemented, Tested*):** Strict Pydantic schemas and a `8192`-byte message size limit (`MAX_WS_MESSAGE_BYTES`) prevent plaintext legal content or write mutations over WebSockets.
- **Single-process hub (*Limitation*):** `RealtimeHub` (`backend/app/realtime/hub.py`) stores rooms and presence in memory inside one backend process. Multi-worker/multi-replica deployments require implementing an external pub/sub `RealtimeBroker` (e.g., Redis or PostgreSQL `LISTEN`/`NOTIFY`).

---

## 8. AI Boundary & Data Handling

- **Provider implementation (*Design decision, Limitation*):** `backend/app/ai/providers/local_deterministic.py` is a deterministic, zero-network Python rule engine implementing `AIServiceProtocol` — **not a generative LLM**. No document text leaves the backend process.
- **Guardrails (*Implemented, Tested*):** Context allowlists, prompt-injection warnings (`backend/app/ai/guardrails.py`), explicit human accept/reject/undo, encrypted AI request/suggestion/feedback storage, and `Cache-Control: no-store`.

---

## 9. Observability, Backup & CI Security Checks

- **Observability (*Implemented*):** `GET /api/v1/health/live`, `GET /api/v1/health/ready`, and internal `GET /api/v1/metrics` (requires `VAIDH_METRICS_TOKEN` Bearer header if set, else loopback IP only; blocked with `403` by Nginx). Structured JSON logging with `X-Request-ID` correlation and recursive redaction of sensitive keys (`password`, `token`, `authorization`, `cookie`, `key_b64`, `ciphertext`, `plaintext`, `content`).
- **Backup & recovery (*Implemented, Tested in CI*):** `backend/app/services/backup.py` provides `pg_dump` logical backups, separated key-inventory export (`0600`), `fcntl.flock` overlap locks, and `verify_restored_documents()`. *Limitation:* no scheduled cron runner, automated alert webhook target, or continuous WAL/PITR archiving is provisioned in this repository.
- **CI checks (`.github/workflows/ci.yml`):**
  - `uv lock --check` and `uvx pip-audit` on locked backend dependencies.
  - Full SQLite regression suite (`pytest`) plus PostgreSQL 17 integration and backup/restore drills.
  - `npm audit --audit-level=moderate`, unit tests, TypeScript typecheck, production `next build`, and negative build check (fails without `NEXT_PUBLIC_API_BASE_URL`).
  - `docker compose -f docker-compose.prod.yml config --quiet` and Docker image builds.
  - *Note:* Live CI status and `pip-audit`/`npm audit` results were not executed locally during this documentation audit.

---

## 10. Summary of Remaining Limitations & Future Work

1. **Single-worker deployment constraint:** In-memory `RealtimeHub` and `SlidingWindowRateLimiter` restrict deployments to 1 backend worker / 1 replica.
2. **Deterministic AI prototype:** Rule-based Python engine, not a validated generative LLM.
3. **No full-database encryption:** Non-sensitive relational metadata remains plaintext in SQLite/PostgreSQL.
4. **No external KMS or automated batch key rotation/retirement:** Keys rely on runtime env injection; old keys must be retained until re-encryption completes.
5. **No outbound email provider:** Password reset and invitation emails are not dispatched automatically.
6. **Reverse-proxy IP trust on Render:** `backend/Dockerfile` defaults `FORWARDED_ALLOW_IPS=127.0.0.1` (Compose pins Nginx to `172.28.0.10`); without verified platform proxy configuration, IP-based rate limiting may observe the proxy IP.
7. **No formal third-party pentest or high-concurrency lock stress suite:** Automated tests cover sequential and targeted PostgreSQL flows, not sustained multi-process write contention.
8. **No external observability/alerting stack or scheduled backup automation** configured in this repository.
9. **Residual deletion limits:** Database `VACUUM`/deletion cannot erase pre-existing backups, OS swap, filesystem snapshots, SSD remnants, or files already downloaded by authorized users.
