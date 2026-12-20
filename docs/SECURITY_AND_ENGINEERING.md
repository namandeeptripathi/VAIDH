# VAIDH — Security & Engineering Controls

This document summarizes the security controls, cryptographic design, concurrency guarantees, and known hardening limits implemented in VAIDH (Milestones 1–7).

> **Important:** VAIDH is a local evaluation prototype, **not** a production-certified system. No formal third-party penetration test or security audit has been performed.

---

## 1. Authentication, Sessions & Password Hashing

- **Password hashing:** Argon2id via `argon2-cffi`.
- **Opaque server-side sessions:** 256-bit random tokens (`secrets.token_urlsafe(32)`) stored only as SHA-256 digests in the `sessions` table.
- **Cookie flags:** `HttpOnly`, `SameSite=Lax`, configurable `Secure` (`VAIDH_SESSION_COOKIE_SECURE=true` for HTTPS deployments).
- **Revocation:** Logout sets `sessions.revoked_at` and immediately disconnects matching WebSocket sessions. Expired or revoked sessions are rejected on every HTTP and WebSocket check.
- **Invitations:** Firm- and matter-scoped, time-limited, email-bound, single-use tokens stored as SHA-256 hashes. Acceptance uses an atomic conditional `UPDATE ... WHERE used_at IS NULL` to prevent double-consumption. Cross-firm invitations are blocked.

---

## 2. Authorization & Cross-Firm Non-Disclosure

- **Centralized enforcement:** `AuthorizationService` (`backend/app/security/authorization.py`) evaluates live database rows on every protected request: active `firm_memberships`, active `matter_memberships`, and explicit action permission in `ROLE_PERMISSIONS`.
- **Non-leakage policy:** Cross-firm and unassigned matter/document access returns `404 Not Found` (`"Resource not found."`) while recording a denied audit event. Active matter members lacking a role action receive `403 Forbidden`.
- **Roles:**
  - `partner`: read, comment, download, search, upload, edit, branch, request review, approve, merge, manage members/invitations.
  - `editor`: read, comment, download, search, upload, edit, branch, request review.
  - `invited_reviewer`: read, comment, download, search (read-only AI actions allowed; `rewrite_text`, edit, approve, merge denied).
- **Legacy M1 compatibility routes:** `edit-check`, `approve-check`, and `merge-check` in `backend/app/api/matters.py` remain mounted strictly as authorization-guard routes covered by `test_authorization.py`.

---

## 3. Encryption at Rest & Purpose-Bound AAD

All sensitive content is encrypted with **AES-256-GCM** using fresh 96-bit CSPRNG nonces and purpose-bound Additional Authenticated Data (AAD), preventing ciphertext swapping across records, matters, or firms:

| Data Asset | Storage Location | AAD Purpose Binding |
| --- | --- | --- |
| Uploaded/imported file blobs | `~/.vaidh/storage/<uuid>.enc` | `{document_id}:{matter_id}:{firm_id}` |
| Extracted document text | `documents.extracted_text_ciphertext_b64` | `extracted_text:{document_id}:{matter_id}:{firm_id}` |
| Editable revision snapshots | `document_revisions.content_ciphertext_b64` | `document_revision:{revision_id}:{editable_document_id}:{matter_id}:{firm_id}` |
| Document comments | `document_comments.body_ciphertext_b64` | `document_comment:{comment_id}:...` |
| Reference notes | `document_references.note_ciphertext_b64` | `document_reference:{ref_id}:...` |
| Review comments & approval notes | `review_comments` / `review_approvals` | `review_comment:...` / `review_approval_note:...` |
| Merge conflict resolutions | `merge_records.resolution_ciphertext_b64` | `merge_resolution:...` |
| AI instructions, requests, suggestions & feedback | `ai_*` tables | `ai_instruction_*`, `ai_request_instruction`, `ai_suggestion_result`, `ai_feedback_note` |

- **Key storage:** Key material lives outside the repository (`VAIDH_STORAGE_KEY_B64` or, in development/test only, `~/.vaidh/vaidh_storage.key` mode `0600`) and is never written to SQLite or logged.
- **Production key safeguards:** When `VAIDH_ENV=production`, `VAIDH_STORAGE_KEY_B64` (exact 32-byte base64 key) and a non-default `VAIDH_STORAGE_KEY_ID` are mandatory. Silent fallback to a local key file and automatic key-file generation (`generate_key_file()`) are disabled. The AES-256-GCM ciphertext format is unchanged, and keys are never rotated automatically.
- **Multi-key decryption ring & rotation (Phase 7E.2):** Historical decryption keys are configured via `VAIDH_STORAGE_PREVIOUS_KEYS_JSON` (a JSON object mapping historical `key_id` → base64 32-byte key, must not duplicate `VAIDH_STORAGE_KEY_ID`). Every encrypted database entity and blob stores its own `*_key_id` column; decryption looks up only that exact key and raises `UnknownKeyError` if absent (never tries arbitrary keys or falls back to plaintext). Controlled rotation uses `EncryptedFileStorage.reencrypt_blob_file()` and `reencrypt_scoped_text()` (authenticate old ciphertext → encrypt with new active key + fresh nonce preserving AAD → verify round-trip → atomic `os.replace`). Retain old keys until every object referencing them has been re-encrypted and verified.
- **Coordinated backup & disaster recovery:** A recoverable backup requires **three separate artifacts**: (1) PostgreSQL point-in-time snapshot/dump, (2) encrypted blob directory (`VAIDH_STORAGE_ROOT`), and (3) off-host, access-controlled encryption key inventory (stored **separately** from DB and blob backups). Restore order: (a) provision active + historical key ring, (b) restore PostgreSQL database and verify Alembic head, (c) restore encrypted blob storage preserving permissions (`0600`), (d) verify snapshot consistency (every DB `documents.storage_key` exists on disk, decrypts cleanly with its `encryption_key_id`, and matches `sha256_checksum`).
- **Startup configuration validation:** When `VAIDH_ENV=production`, startup aborts with `ProductionConfigurationError` unless `VAIDH_SESSION_COOKIE_SECURE=true`, `VAIDH_FRONTEND_ORIGIN` is an explicit `https://` origin without wildcards, `VAIDH_DATABASE_URL` is non-SQLite, `VAIDH_SESSION_COOKIE_NAME` is non-empty, `VAIDH_SESSION_TTL_HOURS > 0`, `VAIDH_DEMO_PASSWORD` is omitted or empty, and encryption key settings (including optional `VAIDH_STORAGE_PREVIOUS_KEYS_JSON`) are valid. Demo seeding (`seed_database`), database reset (`reset_database`), and authentication with the default demo credential are rejected in production. Validation errors never echo secret values.
- **Integrity checks:** Every source file read/download verifies the decrypted SHA-256 checksum against `documents.sha256_checksum`.

---

## 4. Immutability, Concurrency & Idempotency

- **Immutable records:** SQLAlchemy `before_update` event listeners block updates to `DocumentRevision`, `ReviewApproval`, and `MergeRecord`.
- **Atomic CAS updates:** `save_revision`, `save_branch_revision`, `execute_merge`, and `accept_ai_suggestion` use conditional `UPDATE ... WHERE` checks verifying expected head revision ID and `DocumentBranch.status == "active"`.
- **Approval hash binding:** Partner approvals record `resolved_content_sha256`; merge execution refuses any payload whose resolved content hash does not match. Any new branch edit automatically supersedes prior approvals.
- **Safe idempotent replay:** Duplicate saves and merges with matching `idempotency_key` and payload return `200 OK` with `replayed=True` (including `IntegrityError` recovery paths). Reusing a key with different parameters/payload returns `409 idempotency_key_mismatch`.

---

## 5. WebSocket, Upload, Header & Error Hardening

- **WebSocket CSWSH & Auth:** Exact `Origin` match required before `accept()`. Auth cookie and live `READ` permission verified before accepting, on `ping`/`sync`/`presence_update`, and before delivering every mutation or presence broadcast (`build_delivery_auth_check`).
- **Metadata-only payloads:** Strict Pydantic `extra="forbid"` schemas block unexpected fields or legal text on WebSockets.
- **Upload validation:** Allowlisted extensions (`.pdf`, `.docx`), magic-byte and parser checks, 10 MiB default upload limit, 50 MiB cumulative uncompressed DOCX limit, 100x compression-ratio zip-bomb guard (for archives >= 1 MiB uncompressed), negative entry-size check, and filename normalization.
- **Response headers:** `X-Content-Type-Options: nosniff`, `Cache-Control: no-store` on document/editor/branching/AI endpoints (including AI error responses), and RFC 5987 `Content-Disposition` stripping CR/LF/control chars/quotes/backslashes and emitting `filename*=UTF-8''...` for Unicode names.
- **Global exception handling:** `HTTPException`, `RequestValidationError` (`422`), and unhandled `Exception` (`500`) return sanitized JSON `{"error": {"code": ..., "message": ...}}` without leaking stack traces, SQL statements, internal paths, or legal content.
- **Browser storage & XSS:** Zero `localStorage`, `sessionStorage`, `IndexedDB`, or `dangerouslySetInnerHTML` usage in `frontend/src/`.
- **Audit logging:** Append-only `audit_events` records auth events, membership changes, invitations, denials, uploads, downloads, previews (`document.previewed`), revisions, branches, reviews, merges, and AI actions with metadata only.

---

## 6. Security Limitations and Production Hardening

- **Single-process in-memory `RealtimeHub`:** Connections and presence live inside one backend process. Multi-worker production deployment requires an external pub/sub broker implementing `RealtimeBroker` (e.g., Redis or PostgreSQL LISTEN/NOTIFY).
- **No authentication endpoint rate limiting:** Login and invitation endpoints do not yet enforce throttling, CAPTCHA, or account lockout. Add rate limiting at the reverse proxy or API middleware layer before internet exposure.
- **No multithreaded database lock stress testing:** Single-use invitation and idempotent replay guards have been tested sequentially via API tests, not under heavy parallel thread-pool write contention.
- **SQLite prototype constraints:** Single-writer concurrency ceiling and no native row-level security. Production should migrate to PostgreSQL with connection pooling and managed secrets/KMS.
- **Residual data & metadata encryption limits:** Non-sensitive SQLite metadata (IDs, filenames, firm/client/matter names, user emails, provenance hashes, audit metadata) remains plaintext. SQLite `VACUUM`/`secure_delete` cannot erase pre-existing backups, OS swap files, APFS/CoW snapshots, SSD wear-leveling remnants, or copies already downloaded by authorized users.
- **Local TLS & CSRF:** Local development runs over HTTP (`VAIDH_SESSION_COOKIE_SECURE=false`). Production requires HTTPS/TLS termination with `Secure=true` cookies and, if cross-site deployments are introduced, explicit CSRF tokens alongside `SameSite=Lax`.
- **AI prototype scope:** The deterministic local engine prevents external data egress, but it is a rule-based prototype rather than a validated production LLM integration.
